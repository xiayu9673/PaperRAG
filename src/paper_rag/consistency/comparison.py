"""Explain local comparability without making an identity or legal determination."""

from __future__ import annotations

import calendar
import datetime
import re
from collections import defaultdict

from . import native, scope, support

PHASES = {
    "申请": r"提出申请|提交申请|递交申请|递表|申请|申报",
    "受理": r"受理|接件|首次收到申请",
    "审批": r"批准|批复|获批|审批通过",
    "签收": r"签收|领到证|拿到证|领证",
    "开工": r"开工|动工|动土|破土|开建",
    "完工": r"完工|竣工|落成|建成|完建",
    "验收": r"验收|通过终检",
    "试行": r"试行|试点|试用|试运营|试车|试开|试运行|试种|试营业|调试|空载",
    "正式": r"正式(?:对外|开始|投入)?(?:通车|运行|启用|经营|营业|载客|开通|开放)|正式运营|正式售票|全面推行|推广|正式实施",
    "承诺": r"约定|承诺|许诺|计划发|应付|答应给",
    "计酬": r"计酬|按.{1,2}计薪|核算|计价|记工|计算工资",
    "拨付": r"拨付|划出|拨款|拨出|打款|转出",
    "进账": r"到账|进账|入账|转进|到帐|划入|进村账",
    "实领": r"实领|实发|实付|实际收款|实际领取|实际支付|实际拿|拿到钱|领到|收到钱|发到手|实收",
    "登记": r"登记|造册|报名",
    "执行": r"发米|现场参加|实际参加|正式发放",
}
PROCESS = (
    ("申请", "受理", "审批", "签收"),
    ("开工", "完工", "验收", "试行", "正式"),
    ("承诺", "计酬", "拨付", "进账", "实领"),
    ("登记", "执行"),
)
ROLE = re.compile(
    "书记|理事|会计|教师|老师|经理|校长|代表|干部|出纳|站长|司机|班长|护林员|护士|医生|村长|厂长|工人|民警|工号|警号|队员|创办人|主任|联络员|职工|管理员|管理人|技术员|工程师|经办员|调解员|所长"
)
PERSON = re.compile(
    "出生|生于|入职|上班|上岗|报到|到职|就任|上任|调到|调进|调任|退休|当选|转正|工作过|参加工作|开始工作|就职|任职|离职|同名|另一位|重名|工号"
)
ORG = re.compile(
    r"([\u3400-\u9fff]{2,12}?)(派出所|代办所|办证处|办事处|卫生院|小学|中学|医院|公司|合作社|服务站|居委会|村委会|镇|县|厂|乡|社区|窗口|村|站|区|队|局|所)"
)
IDENT = re.compile(
    r"(工号|职工号|代表证|证件号|档案号|编号|学号|警号|员工号|户号)\s*(?:为|是)?\s*([A-Za-z0-9一二三四五六七八九十零〇]+)"
)
NUM = r"[一二三四五六七八九两十\d]{1,3}"
TIME = re.compile(rf"({NUM})[点时](半|\d{{1,2}}分)?")
DATE = re.compile(
    r"(?P<y>(?:19|20)\d{2}|[一二][零〇一二三四五六七八九]{3}|去|今|前|明)年(?:(?P<m>1[012]|0?[1-9]|十[一二]?|[一二三四五六七八九])月(?:(?P<d>[0-3]?\d|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])[日号])?)?"
)
UNCLEAR = re.compile(
    "不清楚|不确定|分不清|不知(?:道)?(?:哪|谁|指|是)|没写|没记下|没留下|缺失|缺页|缺少|残缺|不明|未说明|未附|缺附|未注明|已遗失|已撕|撕掉|拿不准|说不清"
)
BOUND = re.compile(native._BOUND.pattern.replace("至少|", "下限|至少|上限|封顶|最高|最低|"))
BASIS = {
    "person": r"每人|人均|按人",
    "house": r"每户|户均|按户",
    "year": r"年度|每年|一年一共|全年",
    "month": r"每月|月度|一月一共",
    "week": r"每周|上周|这周|一周",
    "day": r"每日|每天",
    "quarter": r"每季度|每季|本季",
    "total": r"累计|历年合计",
    "pre": r"税前",
    "post": r"税后|扣税后",
}
RECIPIENTS = {
    "集体账户": "村账|集体账户|村账户|村委账户|村级账户",
    "个人账户": "农户账户|个人账户|进户|转到农户|个人银行卡|到户",
}
UNKNOWN = "missing"
EXCLUDED = "excluded"
MATCH = "supported"
NA = "na"


def flags(patterns, t):
    return [k for k, v in patterns.items() if re.search(v, t)]


def incompatible(a, b, groups):
    for group in groups:
        x = set(a) & set(group)
        y = set(b) & set(group)
        if len(x) == len(y) == 1 and x != y:
            return next(iter(x)), next(iter(y))
    return None


def places(t):
    result = set()
    for s, suffix in ORG.findall(t):
        head = re.split(
            r"只适用(?:于)?|仅适用(?:于)?|适用于|范围为|仅限|覆盖|指的是|这里是|来自|包括|我在|这位|说的|前者|后者|我叫|属于|我指|是|在|的|由|从|和|与|对|为|到|年|月|日",
            s,
        )[-1]
        if len(head) >= 2:
            result.add(head + suffix)
    return sorted(result)


def number(s):
    return native._number(s) if s and s.count("十") <= 1 else None


def date_span(t, anchor=""):
    if re.search(r"农历|阴历|年前|年左右|年间|年初|年末|年冬|年春|年夏|年秋|年到|年至", t):
        return None
    matches = list(DATE.finditer(t))
    if len(matches) != 1:
        return None
    match = matches[0]
    year = match["y"]
    if len(year) == 1:
        if not anchor:
            return None
        y = int(anchor[:4]) + {"去": -1, "前": -2, "今": 0, "明": 1}[year]
    else:
        y = number(year)
    m = number(match["m"])
    d = number(match["d"])
    try:
        start = datetime.date(y, m or 1, d or 1)
        end = datetime.date(y, m or 12, d or calendar.monthrange(y, m or 12)[1])
    except (ValueError, TypeError):
        return None
    return dict(word=match[0], start=start.isoformat(), end=end.isoformat())


def criterion(name, status, reason, values, refs):
    return dict(name=name, status=status, reason=reason, values=values, refs=[r["id"] for r in refs])


def identity(parts, refs):
    both = "\n".join(parts)
    roles = [sorted(set(ROLE.findall(t))) for t in parts]
    places2 = [places(t) for t in parts]
    numbers = [set(IDENT.findall(t)) for t in parts]
    values = dict(roles=roles, units=places2, identifiers=[sorted(k + v for k, v in row) for row in numbers])

    def verdict(state, why):
        return criterion("主体", state, why, values, refs)

    if re.search(
        "同名不同人|另一个同名|另一位|不同的人|同名的.{0,12}从没在|是两个人|不是同一人|不是一个人|两位同名|同名的另一|分属不同|两人各自|是姐妹俩|跟.{1,10}无亲无故",
        both,
    ):
        return verdict(EXCLUDED, "两端有明确的不同对象说明，不据此认定同一人。")
    if re.search(
        "就是(?:原来|当时|那位)|后来(?:改做|转岗|调到)|前后都指同一|同一位|同一个人|就是后来|同一人的", both
    ) and not re.search("是否|不能确定|不清楚", both):
        return verdict(MATCH, "有跨时段的身份说明，仍须核对该处指代。")
    if not (
        PERSON.search(both) or any(roles) or any(numbers) or any(r["purpose"] == "identity" for r in refs)
    ):
        return verdict(NA, "未发现需要单独辨别身份的线索。")
    if UNCLEAR.search(both) and re.search(
        "哪位|工号|哪一|同名|两位|两个|户号|证号|指代|工种|所指|姓名|哪队", both
    ):
        return verdict(UNKNOWN, "存在多个可能对象，请补充所属单位、工号或当时的指代。")
    if all(numbers):
        if not numbers[0] & numbers[1] and {x[0] for x in numbers[0]} & {x[0] for x in numbers[1]}:
            return verdict(UNKNOWN, "编号不同，需核对发号单位和有效期，暂不能归为同一对象。")
        if numbers[0] & numbers[1]:
            if set(places2[0]) & set(places2[1]) and not re.search(
                "换号|重新编号|编号复用|过期|曾用号", both
            ):
                return verdict(MATCH, "单位及编号有对应，需确认是否处在同一有效期。")
            return verdict(UNKNOWN, "编号相同，发号单位或有效时段仍需核实。")
    if re.search("同名|重名|同姓|另一位|两个都叫", both):
        return verdict(UNKNOWN, "同名不足以确认同一人，请核对所在单位或履历。")
    changed = any(all(x) and set(x[0]).isdisjoint(x[1]) for x in [roles, places2])
    if changed and (all(PERSON.search(t) for t in parts) or all(roles)):
        return verdict(UNKNOWN, "地点、单位或职务不同，可能同名或调任，需补履历。")
    if all(PERSON.search(t) for t in parts) and not set(places2[0]) & set(places2[1]):
        shared_office = set(roles[0]) & set(roles[1])
        # A generic occupation is not a unique identity. Check a named post or tenure.
        if shared_office and all(re.search("首任|第一任|唯一|独任", t) for t in parts):
            contexts = [
                set(re.findall(r"([\u3400-\u9fff]{2,5})的?(?:唯一|首任|第一任|独任)", t)) for t in parts
            ]
            if contexts[0] & contexts[1]:
                return verdict(MATCH, "两端指向相同的特定职务，请核对任期及原名。")
        if shared_office and len(native._grams(parts[0]) & native._grams(parts[1])) >= 5:
            return verdict(NA, "职务及相邻称谓接近，只供对读，不自动合并人物。")
        return verdict(UNKNOWN, "缺少可跨稿对应的身份线索，请先核实人物。")
    return verdict(NA, "职务和姓名只能辅助查找，未自动合并身份。")


def event(parts, dates, refs):
    phases = []
    for t in parts:
        phases.append(
            [
                label
                for label, pattern in PHASES.items()
                if any(
                    not re.search(
                        r"(?:并非|不是|不指|而非|不算|尚未|还没|未曾|非指|不含|而不是)\s*$", t[: m.start()]
                    )
                    for m in re.finditer(pattern, t)
                )
            ]
        )
    basis = [flags(BASIS, t) for t in parts]
    recipients = [flags(RECIPIENTS, t) for t in parts]
    spans = [date_span(t, d) for t, d in zip(parts, dates, strict=True)]
    both = "\n".join(parts)
    values = dict(
        phase=phases,
        basis=basis,
        recipient=recipients,
        time=spans,
        batch=[[m[0] for m in native.BATCH_TAG.finditer(t)] for t in parts],
    )

    def verdict(state, why):
        return criterion("事件", state, why, values, refs)

    if UNCLEAR.search(both) and re.search(
        "收款方|环节|启用|受理|试用|问的|哪一|哪张|哪栏|哪级|账户|哪一项|哪个阶段", both
    ):
        return verdict(UNKNOWN, "原问句或流程环节不明确，请回读对应的问答。")
    if re.search("按日领|按周领|按月领|按天领|按日结算|日结", both) and re.search(
        "月底|年底|才看到钱|实际到账", both
    ):
        return verdict(UNKNOWN, "需核实计酬与实际领取是否同一时间、是否属于同一批人员。")
    change = incompatible(*phases, PROCESS)
    if change:
        return verdict(EXCLUDED, f"分别谈{change[0]}和{change[1]}，两个阶段可以并存。")
    if all(recipients) and set(recipients[0]).isdisjoint(recipients[1]):
        return verdict(EXCLUDED, "两端收款账户不同，不能把两次流转当成同一笔到账。")
    if incompatible(
        *basis, [("person", "house"), ("year", "month", "week", "day", "quarter", "total"), ("pre", "post")]
    ):
        return verdict(EXCLUDED, "统计期间、计量对象或税前税后口径不同。")
    # Two independently scoped appointments can coexist even if the person
    # turns out to be the same. Do not infer two identities from a transfer.
    jobs = [set(re.findall("入职|任职|上任|当选|退休|报到|就职|转正", t)) for t in parts]
    if jobs[0] & jobs[1] and not re.search("生平|唯一|首次|第一次|同一|调任|调到|调进", both):
        regions = [places(t) for t in parts]
        if all(len(z) == 1 for z in regions):
            x, y = regions[0][0], regions[1][0]
            if x != y and x[-1] == y[-1] and x[-1] in "村镇乡县区" and all(ROLE.search(t) for t in parts):
                return verdict(EXCLUDED, "两处任职分属不同地区，不能据此认定是同一次任职。")
    if native._different_batch(*parts):
        return verdict(EXCLUDED, "批次或地点有别，请按具体业务分别对读。")
    if re.search("农历|阴历", both) or any(
        re.search("去年|前年|今年|明年", t) and not d for t, d in zip(parts, dates)
    ):
        return verdict(UNKNOWN, "缺访谈日期或历法依据，无法对齐绝对时间。")
    if all(spans):
        a, b = spans
        values["disjoint"] = a["end"] < b["start"] or b["end"] < a["start"]
        if not values["disjoint"]:
            return verdict(MATCH, "时间区间相交，单凭日期精度差异不能判为分歧。")
        if bool(phases[0]) != bool(phases[1]) and re.search("弄好|下来|头一回|第一次是在|办的|到的", both):
            return verdict(UNKNOWN, "时间不同，但另一端动作含义不明，请核对原问句。")
        return verdict(MATCH, "两段日期不重叠，请确认所说的是同一次动作。")
    if any(len(x) > 1 for x in phases) or re.search("哪一批|哪一步|哪一轮|到底哪|问的是哪", both):
        return verdict(UNKNOWN, "包含多个阶段，需先明确每条陈述的动作和批次。")
    if set(phases[0]) & set(phases[1]):
        return verdict(MATCH, "两端提及相同阶段，仍要核对对象和批次。")
    return verdict(NA, "未识别出可直接比较的时间或动作。")


def hour(t):
    m = TIME.search(t)
    if not m or re.search("小时|分钟", t):
        return None
    v = number(m[1])
    if v is None or not 0 <= v < 24:
        return None
    if v <= 11 and re.search("下午|晚上|午后", t):
        v += 12
    minute = 30 if m[2] == "半" else int(m[2][:-1]) if m[2] else 0
    return v * 60 + minute if minute < 60 else None


ABSOLUTE = r"(?:19|20)\d{2}年(?:\d{1,2}月(?:\d{1,2}日)?)?"


def policy_period(text):
    start = re.search(rf"({ABSOLUTE}).{{0,5}}(执行|实施|施行|生效|有效|起适用|起按)", text)
    cutoff = re.search(rf"(?:截至|截止到?|有效期至|执行到|实施至|施行至|有效至)\s*({ABSOLUTE})", text)
    duration = re.search(rf"({ABSOLUTE})\s*(?:起)?(?:到|至|—|-)\s*({ABSOLUTE})", text)
    if duration:
        return date_span(duration[1]), date_span(duration[2])
    return date_span(start[1]) if start else None, date_span(cutoff[1]) if cutoff else None


def rule(snap, ends, refs):
    policies = []
    actual = []
    anchors = []
    for e in ends:
        u = snap["units"][e["id"]]
        s = snap["sources"][u["source"]]
        if s["edition"] == "policy":
            policies.append(e["exact"])
        else:
            actual.append(e["exact"])
            anchors.append(s["date"])
    rows = [r for r in refs if r["purpose"] in ("scope", "date", "exception", "measure", "event", "stage")]
    for r in rows:
        if r["binding"]["edition"] == "policy":
            policies.append(r["anchor"]["exact"])
        else:
            actual.append(r["anchor"]["exact"])
    p = "\n".join(policies)
    a = "\n".join(actual)
    values = dict(
        issuer=places(p),
        locations=places(a),
        duration=[m[0] for m in DATE.finditer(p)],
        trigger=[m[0] for m in DATE.finditer(a)],
        exceptions=re.findall("例外|补充条款|另行|豁免|除外|不计入|不适用", p),
        subject=re.findall(r"普通户|普通乘客|临时工|固定摊位|流动摊贩|小规模|规模以上|申请人|每户|每人", p),
        limits=[m[0] for m in BOUND.finditer(p)],
        units=[n + u for n, u in native.QUANTITY.findall(a)],
        actions=flags(PHASES, p),
        documents=[r["binding"]["rev"] for r in rows if r["binding"]["edition"] == "policy"],
    )

    def verdict(state, why, conflict=False):
        values["risk"] = conflict
        return criterion("政策", state, why, values, rows)

    if not p:
        if re.search("规定|条例|政策|实施办法|文件要求", a):
            return verdict(UNKNOWN, "目前只有口述规定，需要可核实的政策原件。")
        return verdict(NA, "未引用政策原件。")
    if not any(snap["sources"][snap["units"][e["id"]]["source"]]["edition"] == "policy" for e in ends):
        return verdict(UNKNOWN, "引用的是两份口述，请另将制度原文与具体办理行为配对。")
    if (
        UNCLEAR.search(p)
        or re.search("详见附件|另见附表|另有规定|名单见|范围见|见附录", p)
        and not any(
            r["purpose"] in ("scope", "exception") and r["binding"]["edition"] == "policy" for r in rows
        )
    ):
        return verdict(UNKNOWN, "适用名单、实施日期或例外条款不全，需要补查原件。")
    if re.search("旧规定|更新前|当年旧办法", a):
        return verdict(UNKNOWN, "需补当时有效的版本及业务发生日期。")
    if re.search("不含|明确排除|不适用|另按|仅限|仅适用|只适用|除外", p):
        if any(
            re.search(ex, p) and re.search(ob, a)
            for ex, ob in [
                ("仅限固定摊|不包括流动", "流动摊"),
                ("排除小规模|仅.*规模以上", "小规模"),
                ("固定摊主.*临时.*另按", "临时摊"),
            ]
        ):
            return verdict(EXCLUDED, "该对象不在本条款的适用范围内。")
    if values["issuer"] and values["locations"] and not set(values["issuer"]) & set(values["locations"]):
        if re.search("只适用|仅限|仅适用|不属|只管|不适用|明确排除", p):
            return verdict(EXCLUDED, "文件限定的地点或办理单位与所述业务不同。")
        return verdict(UNKNOWN, "办理地点或机构不同，请核对条款适用地区。")
    if re.search("不在适用|不属.{0,8}范围|明确排除", p):
        return verdict(EXCLUDED, "制度原件明确排除了所述范围。")
    if re.search("例外|补充条款|除外|不计入|豁免", p):
        if not re.search("不设例外|无例外|没有例外", p):
            if re.search("允许|可额外|不计入|豁免", p) and (native._grams(p) & native._grams(a)):
                return verdict(UNKNOWN, "有可能适用的例外，请核对适用对象和特殊条件。")
            return verdict(UNKNOWN, "存在例外条款，需查明是否适用于本次办理。")
    if incompatible(
        flags(BASIS, p),
        flags(BASIS, a),
        [("person", "house"), ("pre", "post"), ("year", "month", "quarter", "week", "day", "total")],
    ):
        return verdict(UNKNOWN, "政策约束与实际行为的计量期间或单位不同。")
    periods = [policy_period(t) for t in policies]
    starts = {x["start"] for x, _ in periods if x}
    stops = {y["end"] for _, y in periods if y}
    if len(starts) > 1 or len(stops) > 1:
        return verdict(UNKNOWN, "条款载明了多个有效时段，请核对所用版本。")
    happened = date_span(a, anchors[0] if anchors else "")
    if starts or stops:
        if not happened:
            return verdict(UNKNOWN, "需要确定业务触发日，不能以访谈日代替。")
        begin = next(iter(starts), "0001-01-01")
        finish = next(iter(stops), "9999-12-31")
        if finish < begin:
            return verdict(UNKNOWN, "条款起止时间矛盾，请查明适用版本。")
        if happened["end"] < begin:
            return verdict(EXCLUDED, "办理发生在规定生效前，需查看此前版本。")
        if happened["start"] > finish:
            return verdict(EXCLUDED, "办理发生在条款截止后，请核对后续版本。")
        if happened["start"] < begin or happened["end"] > finish:
            return verdict(UNKNOWN, "业务期间跨过生效或截止日，请核对具体触发日期。")
    if (
        len(set(values["limits"])) > 1
        or len(policies) > 1
        and re.search("不得|严禁|禁止", p)
        and re.search("可以|允许|准予", p)
    ):
        return verdict(UNKNOWN, "存在多项约束或条款冲突，需先核对有效版本。")
    for b, n, u in BOUND.findall(p):
        same_unit = {u}
        if u in ("次", "趟") and re.search("到场|到访|跑|往返|来回", p + a):
            same_unit.update(("次", "趟"))
        xs = [number(q) for q, unit in native.QUANTITY.findall(a) if unit in same_unit]
        limit = number(n)
        if len(xs) != 1 or xs[0] is None or limit is None:
            return verdict(UNKNOWN, "请补充相同单位、同一期间的实际数量。")
        ok = (
            xs[0] >= limit
            if b in ("下限", "最低", "至少", "不低于", "不少于", "不得少于")
            else xs[0] <= limit
        )
        return verdict(
            MATCH,
            ("数量满足界限，等于界限也符合要求。" if ok else "同一单位的数量越过规则界限，需核对执行情况。"),
            not ok,
        )
    if re.search("营业|开放|关门|闭馆", p) and re.search("关门|关闭|停办|闭馆|打烊", a):
        x, y = hour(a), hour(p)
        if x is not None and y is not None and x < y and re.search("至|到|不得早于", p):
            return verdict(MATCH, "陈述的结束时间早于规定时点，请查当日适用安排。", True)
    if (
        re.search("禁止|不得|严禁", p)
        and re.search("保管|存放|留存|扣留|留置", p)
        and re.search("扣在|被扣|压在|押在|留在|保管了|锁在", a)
        and not re.search("没有|并未|从未|没被", a)
    ):
        return verdict(MATCH, "陈述中有留存行为，请核对禁止性条款的范围。", True)
    if not re.search("规定|不得|必须|禁止|一律|应|须|上限|至多|最多|免费|不收费|严禁", p):
        return verdict(UNKNOWN, "尚缺能核验的义务或限制条款。")
    return verdict(MATCH, "已定位条款及做法，仍需核实触发条件和执行记录。", native._policy_risk(p, a))


def assess(snap, ends, refs=()):
    texts = []
    dates = []
    for e in ends:
        side = [
            r["anchor"]["exact"]
            for r in refs
            if r["target"] == e["id"] and r["binding"]["edition"] != "policy"
        ]
        texts.append("\n".join([e["exact"], *side]))
        dates.append(snap["sources"][snap["units"][e["id"]]["source"]]["date"])
    subject = identity(texts, [r for r in refs if r["purpose"] == "identity"])
    policy = rule(snap, ends, refs)
    timing = event(texts, dates, [r for r in refs if r["purpose"] not in ("identity", "scope", "exception")])
    rows = [subject, timing, policy]
    if policy["status"] != NA:
        ordered = [policy, subject]  # policy dates are not dates of the narrated event
    else:
        ordered = [subject, timing]
    decisive = next(
        (r for status in [EXCLUDED, UNKNOWN, MATCH] for r in ordered if r["status"] == status), None
    )
    return dict(
        criteria=rows,
        status=decisive["status"] if decisive else NA,
        reason=decisive["reason"] if decisive else "请先核对所指对象、事项和时间。",
        depends=[r["id"] for r in refs],
    )


GOODS = re.compile(rf"(?<![零百千万点.\d])({NUM})(桶|袋|箱|包|套|辆|台|斤|公斤|瓶|册|本|张|盒|块|升|吨)")
DELIVERY = re.compile("领|给|发|配|分|实际|到手|收取|拿到|配送")


def incompatible_goods(a, b):
    """Compare one measured physical distribution in the same unit, not totals vs per-household amounts."""
    if not all(DELIVERY.search(t) for t in (a, b)) or re.search(
        "大概|可能|计划|估计|约|至多|至少|最多|左右|不到|多于|少于|合计|一共|总计|每人", a + b
    ):
        return False
    if not re.search("每户|每家|每位|一律|都领|都发|统一", a + b):
        return False
    x, y = GOODS.findall(a), GOODS.findall(b)
    if len(x) != 1 or len(y) != 1 or x[0][1] != y[0][1]:
        return False
    amounts = [number(t[0][0]) for t in (x, y)]
    return None not in amounts and amounts[0] != amounts[1]


def screening(snap, engine, vector=False):
    """Keep the original menu for discovery; triage potential alerts separately."""
    result = native.candidates(snap, engine, vector)
    parts = native.pieces(snap)
    grouped = defaultdict(list)
    for hit in result["hits"]:
        grouped[tuple(f"{e['id']}@{e['start']}" for e in hit["ends"])].append(hit)
    hits = []
    excluded = []
    for edge in result["menu"]:
        rows = grouped[tuple(edge)]
        x, y = (parts[k] for k in edge)
        docs = [snap["sources"][snap["units"][p["id"]]["source"]] for p in (x, y)]
        is_rule = any(not d["group"] for d in docs)
        if not rows:
            a, b = x["text"], y["text"]
            shared = native._grams(a) & native._grams(b)
            if len(shared) < 2:
                continue
            if not is_rule:
                if len(shared) >= 4 and incompatible_goods(a, b):
                    rows = [
                        dict(actor="local", kind="C", reason="同类发放的数量不同，请核实对应批次和每户口径。")
                    ]
                elif not (
                    re.search("按日领|日结|按日结算|按周领|按月领|按天领", a + b)
                    or all(PERSON.search(t) and DATE.search(t) for t in (a, b))
                    and any(
                        g
                        not in {
                            "上任",
                            "入职",
                            "年入",
                            "年上",
                            "出生",
                            "工作",
                            "上班",
                            "调入",
                            "年出",
                            "转正",
                            "年调",
                            "退休",
                        }
                        for g in shared
                    )
                ):
                    continue
        ends = [scope.end(snap, p["id"], p["text"], p["offset"]) for p in (x, y)]
        for row in rows:
            row.setdefault("ends", ends)
        result_check = assess(snap, ends)
        policy = result_check["criteria"][2]
        if result_check["status"] == EXCLUDED:
            if rows:
                excluded.append(dict(ids=[e["id"] for e in ends], reason=result_check["reason"]))
            continue
        if is_rule and any(
            not d["group"] and len(snap["units"][t["id"]]["text"]) > support.LIMIT
            for d, t in zip(docs, (x, y))
        ):
            if rows:
                hits.append(
                    dict(
                        ends=ends,
                        actor="local",
                        kind="U",
                        reason="条款已分片，请先核实整条的适用范围和例外。",
                    )
                )
            continue
        if is_rule and policy["values"]["risk"]:
            rows = [dict(ends=ends, actor="local", kind="R", reason=policy["reason"])]
        if not rows and (is_rule or result_check["status"] != UNKNOWN):
            continue
        if any(h["kind"] == "T" for h in rows) and not native.NEG.search(x["text"] + y["text"]):
            quantities = [native.QUANTITY.findall(DATE.sub("", s["text"])) for s in (x, y)]
            if not all(quantities):
                rows = [r for r in rows if r["kind"] != "C"]
        if (
            result_check["status"] == UNKNOWN
            and "访谈日期" in result_check["reason"]
            and any(h["kind"] == "C" for h in rows)
            and (
                set(re.findall("今年|去年|前年|明年", x["text"]))
                & set(re.findall("今年|去年|前年|明年", y["text"]))
            )
        ):
            # Preserve the substantive lead, but explicitly flag the missing time anchor.
            hits.extend(
                dict(r, reason="先确认两稿是否指同一年度。" + r["reason"]) for r in rows if r["kind"] != "T"
            )
            continue
        if (
            rows
            and all(h["kind"] in ("V", "A") for h in rows)
            and result_check["criteria"][0]["status"] not in (EXCLUDED, UNKNOWN)
        ):
            hits.extend(rows)
            continue
        if result_check["status"] == UNKNOWN:
            hits.append(dict(ends=ends, actor="local", kind="U", reason=result_check["reason"]))
        else:
            hits.extend(rows)
    return dict(result, hits=hits, version="comparison-2", exclusions=excluded)
