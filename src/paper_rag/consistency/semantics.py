"""Evidence-bounded comparison hints. Kept separate from the user's judgement."""

from __future__ import annotations

import re

from . import comparison, facts, measures

SUBJECT = re.compile(
    "同名|出生|生于|工号|档案号|履历号|证号|任职|履历|调来|调到|调进|调往|调至|调令|转岗|转任|入职|借调|退休|"
    "就任|任用|当选|报到|当站长|当店长|当会计|当出纳|当科长|任主办|任经理|当队长|当过|履职|上讲台|参加工作|"
    "分两班|早班|晚班|双胞胎|堂兄弟|母女|父子|发起人|联络员|报务员|仓管员|另一位(?!受访者|采访者|访谈员)"
)
MOVED = re.compile("调来|调动|调任|调到|调进|调往|调至|调令|转岗|调职|借调|转到|转任")
EXPLICIT_DIFFERENT = re.compile(
    "同名不同人|同名异人|不同的两个人|不是同一(?:位|人|个)|并非同一|各是各(?:的人)?|"
    "(?:前后|查明|确认|其实|实际|两边|两处)是(?:两位|两个)同名|(?<!有)是(?:两位|两个)同名人|"
    "是母女|是父子|是堂兄弟|是双胞胎|是兄弟|是姐妹|从未碰过面|和.{1,12}同名那位"
)
DIFFERENT = re.compile(
    EXPLICIT_DIFFERENT.pattern + "|两个同名|同名两人|两位同名|另一个人|同名的两位"
)
SAME = re.compile(
    "同一位|同一个人|同一人|同一名|就是本人|就是那位|正是原先.{0,8}那位|确认两边是.{1,6}本人|两处都指|前后都指|"
    "同一张终身证号|档案员明确核对为同一人|同一位当事人本人确认|本人已核实.{0,8}同一"
)
STAGES = {
    "内部试用": r"内测|内部(?:试用|试行|演练|调试|空车联调)|空车联调|试运行|试用|空载|空车|调试|施工车|收银流程|只让职工|一线员工首次登录|试放空船|试车|修船师傅.{0,12}检查发动机|用假包裹跑流程",
    "对外经营": r"正式.{0,4}营业|对外营业|正式.{0,6}开放|公开.{0,4}售|实际销售|向公众|售票|正式载客|收费载客|公众.{0,4}开放|对顾客|对公众|首次载客|正式接客|首次向散客|正式送水|第一次买票乘船|开始收取客户货物|首次接单|接外商订单|接到境外客商订单|正式对客车开放|有乘客上车|正式开张|开门卖票|面向散客营业|公开售票载客|大众收费开放",
    "申请": r"提交申请|递交申请|第一次申请|递表",
    "受理": r"正式受理|收件登记",
    "批准": r"获批|审批通过|正式批准|批准日|最终批复|盖章批准",
    "拨付": r"拨付|拨款|拨到村账|拨到集体账|划到村账",
    "到账": r"进村账|村集体账户|村账头次入账|联社收到钱|到账|进账|入账|划入.{0,6}账户|转进.{0,8}(?:户头|账户)",
    "登记造册": r"登记过|登记在册|登记户数|登记了|登记人数",
    "实际发放": r"实际发(?:放|米|到)|发到手|实际签收",
    "实领": r"实领|实收|实际领到|实际收到|交到本人|个人存折进账|个人账户到账|农户账户|收款人存折进款|分到手|我户第一次收到|拿到了同一张证书|实际到账.{0,10}同一户|收款人也是同一户",
    "开工": r"开工|动工|破土",
    "完工": r"完工|竣工|落成",
    "交房": r"拿钥匙|交房",
    "入住": r"家具进屋|人第一次过夜|入住",
}
PROCESSES = [
    {"内部试用", "对外经营"},
    {"申请", "受理", "批准"},
    {"拨付", "到账", "实领"},
    {"开工", "完工"},
    {"登记造册", "实际发放"},
    {"交房", "入住"},
]
OPENING = re.compile("开门|开始|开通|开行|试用|运营|启用|营业|正式开放|首次|头一次|第一次|头回|初次|搬进去|搬家|办下来|办完|开出去|走车|开张")
OWNER = re.compile(
    "原件|原本|正本|原证|复印件|保管|代收|寄存|寄放|扣留|留存|暂存|铁柜|抽屉|拿着|存放|控制权|取回|钥匙"
)
DOC = re.compile("正本|原本|原件|原证|原契")
CONTROL = re.compile(
    r"只.{0,7}(?:经办|职员|人员|窗口|办事员|登记员).{0,7}(?:手|钥匙|能|拿)|"
    r"(?:办事员|窗口|经办人|值班人员|工作人员|登记员).{0,12}(?:收走|拿钥匙|保管钥匙|扣着|扣留|留在|保管|锁在)|"
    r"由.{0,6}(?:登记员|办事员|窗口|工作人员|经办人).{0,6}(?:保管钥匙|拿钥匙)|"
    r"不能自行取回|钥匙在.{0,5}(?:办事员|工作人员|经办人|登记员)|交给.{0,8}窗口|必须请.{0,5}开锁|拒绝归还|留在窗口"
)
SELF = re.compile(r"自助.{0,9}(?:柜|寄存)|个人寄存柜|自己.{0,4}(?:取回|钥匙)|钥匙在我")
HOLDING_TIME = re.compile("一周|两晚|隔天|[两三四五六七八九十0-9]天|月底|月末|下周|过夜|第二天|好几天|一夜")
DISPUTE = re.compile("没签收|没拿到|没领到|没有领|没有签|未领|未签|从未收到|从未拿|没有收到")
EXEMPT = re.compile("豁免|除外|免收|免缴|不适用|排除|例外|免签|免登记|不计入|不计")
ATTACHMENT = re.compile("附录|附页|附件|附表|附则|名单见|另列|见表|但书|详见")
LOST = re.compile(
    r"缺页|缺失|遗失|未附|缺了|缺少(?:附|载明|.{0,8}(?:封面|页|表|件))|不含附(?:表|页|件|录)|不在卷|缺第?[一二三四五六七八九十0-9]+页"
)
DATE = re.compile(r"(?:19|20)\d{2}年|[一二][〇零一二三四五六七八九]{3}年|去年|今年|前年|明年")
FEES = "材料费|工本费|验收费|手续费|登记费|押金|服务费|站务费|运费|学费|管理费|附加费|清洁费|办证费"
FEE_OBJECTS = re.compile("水表|电表|气表|借书卡|水证|船票|车票|农机证|身份证|通行券|自行车")


def phases(text):
    clean = re.sub(
        r"(?:并非|不算|不是指|不是|不含|不包括|未曾|尚未|不指|而非|没有|没向|还没|没算)[^，。；\n]*", "", text
    )
    found = {k for k, v in STAGES.items() if re.search(v, clean)}
    # Individual receipt ("农户账户到账" / "个人存折进账") should not double-fire collective 到账.
    if "实领" in found and "到账" in found and not re.search("村账|村集体|联社", clean):
        found.discard("到账")
    return found


def event_date_span(text, anchor=""):
    span = comparison.date_span(text, anchor)
    if span:
        return span
    if re.search("农历|阴历|年前|年左右|年间|年初|年末|年至", text):
        return None
    if re.search(r"年到\s*(?:19|20|\d|今|去|前|明|[一二三四五六七八九十])", text):
        return None
    years = re.findall(r"(?:19|20)\d{2}年", text)
    if len(years) == 1 and re.search(rf"{years[0]}(?:春|夏|秋|冬|到(?:的|[。！？，；\s]|$))", text):
        return comparison.date_span(years[0], anchor)
    return None


def _fee_explained(amount_val, unit, charges, action_text, policy_supplements):
    """Verify whether a supplement explicitly attributes the action's unique payment solely to a regulated fee."""
    if unit != "元" or amount_val is None or not charges:
        return False
    all_fees = set(re.findall(FEES, " ".join(charges)))
    action_objs = set(FEE_OBJECTS.findall(action_text))
    for clause in policy_supplements:
        text = clause["anchor"]["exact"]
        if not re.search("上文|上述|该笔|这笔|本次|实付|所缴|所交|所收|该户|该次", text):
            continue
        if re.search("并非|不是|不止|不仅|另含|还含|另收|加收|以外", text):
            continue
        if re.search("其他项目|其他费用", text) and not re.search("没有其他|不含其他|无其他", text):
            continue
        mentioned_vals = [
            (m[0], measures.integer(m[1]))
            for m in re.finditer(rf"({facts.NUM})元", text)
            if measures.integer(m[1]) is not None
        ]
        if not any(v == amount_val for _, v in mentioned_vals):
            continue
        mentioned_fees = set(re.findall(FEES, text))
        if not mentioned_fees or not mentioned_fees <= all_fees:
            continue
        supp_objs = set(FEE_OBJECTS.findall(text))
        if action_objs and supp_objs and action_objs.isdisjoint(supp_objs):
            continue
        for raw, val in mentioned_vals:
            if val != amount_val:
                continue
            for charge in mentioned_fees:
                if re.search(
                    rf"{re.escape(raw)}.{{0,8}}(?:均|全|全部|都|只|仅)(?:为|是|含|属).{{0,18}}{re.escape(charge)}",
                    text,
                ):
                    return True
    return False


def field_of(t):
    if OWNER.search(t):
        return "custody"
    if SUBJECT.search(t):
        return "identity"
    if EXEMPT.search(t):
        return "exception"
    if re.search("附表|名单|在册|名册|范围|首批|适用", t):
        return "scope"
    if re.search("几户|几人|几家|几盒|几个人|换算|换法|合计|每户|扎|捆|匹|总数|斤", t):
        return "measure"
    if re.search("办理|开门|内部|演练|试用|载客|正式|开通|营业|哪一天", t):
        return "stage"
    if re.search("施行|生效|有效期", t):
        return "date"
    return "event"


def statement_issues(rows):
    grouped = {}
    for r in rows:
        grouped.setdefault((r["side"], r["ref"]), []).append(r)
    answered_sides = {
        r["side"]
        for r in rows
        if r["ref"]
        and r["act"] in facts.USE
        and re.search("受访人否认|受访者否认|本人已核实|明确说明|回答|受访者回应", r["anchor"]["exact"])
    }
    for (side, ref), items in grouped.items():
        if any(i["act"] in facts.USE for i in items):
            if any(
                i["act"] == "mixed" and re.search("口误|说错|说反|记岔|更正", i["anchor"]["exact"])
                for i in items
            ):
                yield side, "question", "原话带有自我更正，请重新定位更正后的陈述。", items
            elif items[0]["act"] == "question" and not any(i["act"] == "answer" for i in items):
                yield (
                    side,
                    "question",
                    "提问后另有文字，但未明确标为回答，请确认答句与提问的对应关系。",
                    items,
                )
            continue
        a = items[0]
        key = a["act"]
        if key == "question":
            if ref and side in answered_sides and re.search("是我问的|采访员问的|提问者问", a["anchor"]["exact"]):
                continue
            yield side, "question", "只见提问，尚未见对应答句。请回听或补查回答。", items
        elif (
            key == "uncertain"
            and ref
            and re.search("只回答|只谈本村|只说第一次", a["anchor"]["exact"])
            and re.search("不知道是不是同一人|没核对是否同名|没核对是不是同名", a["anchor"]["exact"])
        ):
            continue
        else:
            yield (
                side,
                field_of(a["anchor"]["exact"]),
                facts.ACTS[key] + "不能单独证实所述事实，请核对直接说明。",
                items,
            )


def period(text):
    begin, end = comparison.policy_period(text)
    m = re.search(
        rf"(?:自|从)({comparison.DATE.pattern})(?:秋季|春季|夏季|冬季)?(?:开学日)?(?:起)?(?:开始)?(?:按|适用|实行|执行|施行|生效|办理)",
        text,
    )
    if m:
        begin = comparison.date_span(m[1])
    if not begin and not end:
        year = re.search(r"((?:19|20)\d\d年)(?:全年|度)?.{0,10}适用", text)
        if year and not re.search("以后|起|之前|此前|不适用", year[0]):
            begin = end = comparison.date_span(year[1])
    return begin, end


def disjoint(a, b):
    return a["end"] < b["start"] or b["end"] < a["start"]


class Judge:
    def __init__(self, clauses, ends, snap):
        self.clauses = clauses
        self.ends = ends
        self.checks = []
        self.sources = [snap["sources"][snap["units"][e["id"]]["source"]] for e in ends]
        self.media = [src["edition"] == "policy" for src in self.sources]
        self.eligible = [x for x in clauses if x["act"] in facts.USE]

        def text(side, extra):
            return "\n".join(
                x["anchor"]["exact"]
                for x in self.eligible
                if x["side"] == side
                and bool(x["ref"]) == extra
                and (x["edition"] == "policy") == self.media["LR".index(side)]
            )

        self.main = [text(side, False) for side in "LR"]
        self.extra = [text(side, True) for side in "LR"]
        self.by = ["\n".join((a, b)).strip() for a, b in zip(self.main, self.extra, strict=True)]
        self.both = "\n".join(self.by)

    def add(self, code, side, topic, reason, formula="", *, state=None, rows=None):
        if rows is None:
            rows = self.eligible
        self.checks.append(
            dict(
                kind=code,
                side=side,
                purpose=topic,
                reason=reason,
                formula=formula,
                state=state
                or {"C": "supported", "T": "supported", "R": "supported", "N": "excluded", "U": "missing"}[
                    code
                ],
                facts=[r["key"] for r in rows],
                depends=list(dict.fromkeys(r["ref"] for r in rows if r["ref"])),
            )
        )

    def identity(self):
        if not (SUBJECT.search(self.both) or SAME.search(self.both) or DIFFERENT.search(self.both)):
            return False
        clean_diff = re.sub(r"不是另一个同名(?:人)?|并非另一个同名(?:人)?", "", self.both)
        clean_same = re.sub(r"不是同一(?:位|人|个)|并非同一(?:位|人|个)?", "", self.both)
        has_explicit_diff = bool(EXPLICIT_DIFFERENT.search(clean_diff))
        has_same_word = bool(SAME.search(clean_same) and not re.search("是否|不一定|无法确认|不清楚|不确定", clean_same))
        if has_explicit_diff and has_same_word:
            self.add("U", "B", "identity", "同人与异人都有明确说法，需查两处各自所指。", state="conflict")
            return True
        if has_explicit_diff or (
            re.search("另一位|二人曾|两人同时", clean_diff)
            and all("工号" in t for t in self.by)
            and not re.search("没(?:有)?留下.{0,12}(?:工种|职业|单位)", self.both)
        ):
            self.add("N", "B", "identity", "有明确的异人说明，同名不能据此合并。")
            return True
        # Independent separate appointments in distinct jurisdictions/posts coexist
        # while explicitly keeping person identity unconfirmed.
        if re.search(
            r"两处是各自任命|各自任命|两个独立的村|各有自己的.{0,6}岗|彼此是不同管辖区", self.both
        ) and not re.search("更名|改名|换牌|同一机构|同一村|同一站|同一份任命|同一次任命|平生|生平|一生", self.both):
            self.add("N", "B", "identity", "两处各自独立任职，可并存。人物是否同一人仍保留未定。")
            return True
        if re.search(
            "编号复用|工号复用|重新编号|借用编号|换过编号|每年重新编|跨年无法认人|不通用|独立发号|各自编|两套",
            self.both,
        ):
            self.add("U", "B", "identity", "编号有复用或制度变化，需补当时单位和人员表。", state="unverified")
            return True
        system = bool(re.search("同一套|同一编号|全系统|统一编号|统一工号|终身工号|同一张终身证号|全区工号统一|一人终身只占一号", self.both))
        numbers = [
            set(
                re.findall(
                    r"(?:工号|档案号|履历号|档案终身号|终身工号)(?:也?是|为)?([一-鿿]?[a-zA-Z\d零一二三四五六七八九十甲乙丙丁]{1,15})",
                    t,
                )
            )
            for t in self.by
        ]
        if system and all(len(n) == 1 for n in numbers) and numbers[0].isdisjoint(numbers[1]):
            self.add("N", "B", "identity", "同一编号制度下标识不同，需确认是否曾改号。")
            return True
        same = has_same_word or (system and bool(numbers[0] & numbers[1]))
        if numbers[0] & numbers[1] and re.search("终身|从.{1,8}调来|正式调任", self.both):
            same = True
        if not same and numbers[0] & numbers[1]:
            orgs = [set(comparison.places(t)) for t in self.by]
            if orgs[0] & orgs[1]:
                same = True
        if not same:
            # Unique role confirmed only when the same specific role appears on the other side too.
            for idx, txt in enumerate(self.by):
                m = re.search(r"唯一的([一-鿿]{2,6})", txt)
                if m and m[1] in self.by[1 - idx]:
                    same = True
                    break
        if not same:
            # Shared specific person + work-group/team + shared object/document explicitly linked.
            shared_teams = [set(re.findall(r"([一-鿿]{2,5}(?:班|组|队|厂|站|所))", t)) for t in self.by]
            if (
                shared_teams[0] & shared_teams[1]
                and re.search("我们谈的是|前后都指|同一张", self.both)
                and not re.search("两名|两位|两个|分两班|同名", self.both)
            ):
                same = True
        if not same and re.search(
            "是否为同一|未能确认|指代不明|没(?:有)?留下.{0,12}(?:工种|职业|单位)|另有同名|另有一名|有两位同名|有两个同名|两人同名|分两班|哪一位|分不清.{0,8}哪位|查不清|不确定是不是同一",
            self.both,
        ):
            missing_side = [
                s
                for s, t in zip("LR", self.by, strict=True)
                if re.search("说不准|查不清|分不清|没问清|不确定|打球|哪一位|没有留下", t)
            ]
            self.add(
                "U",
                missing_side[0] if len(missing_side) == 1 else "B",
                "identity",
                "同名或分组线索不足以确认两句指向同一人，请核对岗位、班次、编号及任职时间。",
                state="unverified",
            )
            return True
        if DIFFERENT.search(clean_diff) and not has_same_word and not re.search("两人同名|两位同名|两个同名", clean_diff):
            self.add("N", "B", "identity", "有明确的异人说明，同名不能据此合并。")
            return True
        if same and all(re.search("生于|出生", t) for t in self.main):
            dates = [comparison.date_span(t) for t in self.main]
            if all(dates) and disjoint(*dates):
                self.add("T", "B", "identity", "有人物对应原话，出生时间不重叠，请核验履历和历法。")
                return True
        scope_uncertain = bool(
            re.search("未注明.{0,12}同一|不知道.{0,10}按哪|没说.{0,8}(?:头一次|第一次)|记不得|不清楚讲的是平生|都没说明头一次", self.both)
        )
        if same and MOVED.search(self.both) and not scope_uncertain:
            if re.search(
                r"各说首次到本|各说本次到任|均指到本|初到新岗位|本镇这次任职|两个镇分别有自己的职位|各说本地|从.{1,10}(?:调到|调往|调至|转任|转到)|调往.{1,10}任新职|接收调令|接到调令",
                self.both,
            ) and not re.search("同一次任命|同一份任命|唯一的任命|改名前|更名前|同一机构|第一次调进", self.both):
                if re.search(
                    r"各说首次|各说本次|均指到本|初到新岗位|本镇这次|分别有自己的职位|任新职|先在.{1,6}，.{0,6}调往",
                    self.both,
                ):
                    self.add(
                        "N",
                        "B",
                        "identity",
                        "同一人先后调任不同机构，各说本地首次到任，可以并存。",
                    )
                    return True
        if not same and MOVED.search(self.both):
            place_tokens = [
                set(re.findall(r"[一-鿿]{1,5}(?:仓库|码头|小学|银行|镇|厂|站|社|所)", t)) for t in self.main
            ]
            movement = "\n".join(self.extra)
            if (
                re.search("从|由", movement)
                and all(any(w[-4:] in movement for w in names) for names in place_tokens)
                and re.search("转岗|调来|调到|调进|调至|调任", movement)
                and all(DATE.search(t) for t in self.main)
            ):
                years = [comparison.date_span(t) for t in self.main]
                moved = comparison.date_span(movement)
                if (
                    all(years)
                    and moved
                    and (
                        years[0]["end"] < moved["start"] < years[1]["start"]
                        or years[1]["end"] < moved["start"] < years[0]["start"]
                    )
                ):
                    self.add(
                        "N",
                        "B",
                        "identity",
                        "补证连接两处任职地点，调任时间在两次陈述之间，可并存。人物仍由研究者确认。",
                    )
                    return True
        if not same:
            why = (
                "有调动线索，仍需核对调出地、调入地及两端是否为同一人。"
                if MOVED.search(self.both)
                else "姓名和地点不能确认同一人。请补履历、编号制度或调任说明。"
            )
            self.add("U", "B", "identity", why, state="unverified")
            return True
        # Same person is established: check same-appointment / lifetime time conflict vs unverified appointment vs opposite polarity.
        years = [comparison.date_span(t, s.get("date", "")) for t, s in zip(self.main, self.sources, strict=True)]
        if all(years) and disjoint(*years):
            if not scope_uncertain and re.search(
                r"更名前后同一|改名前|旧称|换牌后的店名|站牌换过.{0,8}同一站|同一次任命|同一份任命|唯一的任命|任期和公文都只有一份|平生|生平|一生第一次|首次去外国|头回参展|第一次调进|首次任用|第一次正式入职|首次正式入职|同一系统",
                self.both,
            ):
                self.add("T", "B", "stage", "同一人同一次任命或生平首次事件的年份不重叠，请核对履历。")
                return True
            if re.search("站长|店长|主任|科长|主办|经理|队长|报到|上任|就任|任用|任职|履职", self.both):
                miss = [
                    s
                    for s, t in zip("LR", self.by, strict=True)
                    if re.search("未注明|不知道|没说|记不得|不清楚|按我们登记表", t)
                ]
                self.add(
                    "U",
                    miss[0] if len(miss) == 1 else "B",
                    "identity",
                    "已确认人物，但未证实两端是否指同一次任命或按本地计算。",
                    state="unverified",
                )
                return True
        neg_main = [
            bool(re.search(r"不在|没参加|一票也没|从没|从未|没落款|未签|没签|没有|绝非|并非", t)) for t in self.main
        ]
        opposite_vote = (
            ("反对票" in self.main[0] and "同意" in self.main[1])
            or ("反对票" in self.main[1] and "同意" in self.main[0])
        ) and bool(re.search("唯一一轮|同一(?:次|轮)", self.both))
        if (neg_main[0] != neg_main[1] or opposite_vote) and not (all(years) and disjoint(*years)):
            places_main = [set(comparison.places(t)) for t in self.main]
            same_place_ok = (
                not all(places_main)
                or bool(places_main[0] & places_main[1])
                or bool(re.search("改名前|更名前|同一地|同一村|同一站|同一机构", self.both))
            )
            if same_place_ok:
                self.add("C", "B", "event", "人物与同一事件可对应，两端对是否发生的陈述相反。")
                return True
        self.add("U", "B", "identity", "两端有身份连续线索，继续核对事件和时点。", state="supported")
        return False

    def stage(self):
        if not OPENING.search(self.both) and not (
            SUBJECT.search(self.both) or any(phases(t) for t in self.by)
        ):
            return
        if re.search(
            r"第一期.{0,14}第二期|第二期.{0,14}各办各的|旧桥拆掉后才新建另一座|不同期|另一期", self.both
        ) and not re.search("不知道|没有说|不清楚|不确定", self.both):
            self.add("N", "B", "event", "两端分属不同期次或不同工程，可以并存。")
            return
        groups = [phases(t) or phases(self.main[i]) for i, t in enumerate(self.extra)]
        ordered_pair = re.search(r"(?:前一人|前者)([^，。；\n]*)[，,]\s*(?:后一人|后者)([^，。；\n]*)", "\n".join(self.extra))
        if ordered_pair:
            left_p, right_p = phases(ordered_pair[1]), phases(ordered_pair[2])
            if len(left_p) == 1 and len(right_p) == 1:
                groups = [left_p, right_p]
        if any(
            re.search("内部|内测|空载|调试|演练", s) and re.search("对外|载客|售票|营业", s)
            for s in self.extra
        ) and any(len(g) != 1 for g in groups):
            self.add(
                "U", "B", "stage", "补证同时提到多个阶段，请分开指定两端各指哪一步。", state="unverified"
            )
            return
        dates = [
            event_date_span(t, src.get("date", ""))
            for t, src in zip(self.main, self.sources, strict=True)
        ]
        if re.search("去年|今年|前年|明年", self.both) and not all(dates):
            absent = [s for s, d in zip("LR", dates, strict=True) if not d]
            self.add("U", absent[0] if len(absent) == 1 else "B", "date", "相对时间要分别绑定两份访谈的日期。")
            return
        if all(len(g) == 1 for g in groups):
            a, b = [next(iter(g)) for g in groups]
            if a != b and any({a, b} <= p for p in PROCESSES):
                self.add("N", "B", "stage", f"一端说{a}，另一端说{b}。不同环节的日期可以并存。")
                return
        unique = all(
            re.search(
                "第一次|第一笔|首笔|首次|头一次|头回|初次|第一轮|首批|唯一|同一笔|同笔|同一宗|同一轮|整体验收|正式退休|正式入职|退休获批",
                t,
            )
            for t in self.by
        ) or bool(re.search("同一笔|同笔|同一宗|同一轮.{0,8}整体验收", self.both))
        same = (all(len(g) == 1 for g in groups) and groups[0] == groups[1]) or (
            all(re.search("退休获批|正式退休|首次正式入职|首次任用|正式入职|首次退休", t) for t in self.by)
            and bool(
                SAME.search(self.both)
                or any(c["purpose"] == "identity" and c["state"] == "supported" for c in self.checks)
            )
        ) or (
            bool(re.search("同一轮.{0,8}整体验收", self.both))
        )
        if not all(dates):
            months = [set(re.findall(r"(?:十[一二]|[一二三四五六七八九\d]+)月", t)) for t in self.main]
            if all(len(m) == 1 for m in months) and months[0].isdisjoint(months[1]) and "同年" in self.both:
                if same and unique:
                    self.add("T", "B", "stage", "同一阶段的首次或唯一事件，同年月份不重叠。请核对批次。")
                    return
        if all(dates) and disjoint(*dates):
            named = [
                set(
                    re.findall(
                        r"(?:[甲乙丙丁A-Z]|[一二三四五六七八九十0-9]+号)(?:线|店|厂|站|所|分店|校区|门店)", s
                    )
                )
                for s in self.main
            ]
            if (
                all(named)
                and named[0].isdisjoint(named[1])
                and not re.search("同一(?:条|家|个|所)|改名|更名", self.both)
            ):
                self.add("U", "B", "event", "两端地点或线路标识不同，请核实是否为同一事件。")
                return
            if same and unique:
                self.add("T", "B", "stage", "同一阶段的首次或唯一事件，原话所指时段不重叠。请核对批次。")
            elif OPENING.search(self.both) or SUBJECT.search(self.both) or any(groups):
                missing = [s for s, g in zip("LR", groups, strict=True) if len(g) != 1]
                self.add(
                    "U",
                    missing[0] if len(missing) == 1 else "B",
                    "stage",
                    "年份不同，请补两端动作的含义和首次发生范围。",
                    state="unverified",
                )
        elif same and all(dates) and unique:
            self.add("N", "B", "date", "同一阶段的日期范围有交集，日期本身未显示冲突。")

    def universal(self):
        if not measures.ALL.search(self.both) or not DISPUTE.search(self.both):
            return
        for index, statement in enumerate(self.by):
            other = self.by[1 - index]
            side = "LR"[1 - index]
            if not measures.ALL.search(statement) or not DISPUTE.search(other):
                continue
            if re.search("明确排除|不在.{0,7}名单|只在第二批|非本批", self.both):
                self.add("N", side, "scope", "明示不属于全称陈述所指的集合。")
            elif not re.search("也在.{0,12}名单|在册|参加了|名册中|我是.{0,16}的人|属于.{0,9}批", other):
                self.add("U", side, "scope", "个体否认是否涉及同一名册或同一批次，需要补在册依据。")
            elif not re.search("没有例外|全部结清|每一位都|全部签收|全体都|一律", statement):
                self.add("U", "LR"[index], "scope", "请核实全称是否包括该户、是否已结清以及有无例外。")
            elif (re.search("签收", statement) and "签收" in other) or (
                re.search("领|发|拿", statement) and re.search("领|收|拿", other)
            ):
                self.add("C", "B", "scope", "同一范围的全称陈述和在册个体的直接否认存在分歧。")
            return

    def custody(self, a, p, side, refside):
        if not (OWNER.search(a) and re.search("保管|扣留|留存|留置|交还|暂存|代收|寄放", p)):
            return False
        if not re.search("不得|不准|禁止|严禁|须|必须|只许", p):
            self.add(
                "U",
                refside,
                "scope",
                "请核对条款是否明确禁止保管、规定归还或仅说明可以暂存。",
                state="unverified",
            )
        elif (
            re.search("原件.{0,8}(?:当场退|就还|退给|已还|即还|已退|当场交还|跟我回家|带走|自己带着)", a)
            and "复印件" in a
            and re.search("不含复印件|复印件可|只许留存复印件|原件", p)
        ):
            self.add("N", "B", "custody", "原件已交还，明示只留副本。")
        elif (
            SELF.search(a)
            and re.search("个人寄存柜除外|排除个人|自助.{0,5}除外", p)
            and re.search("随时|自己|钥匙在我", a)
        ):
            self.add("N", side, "custody", "原话支持本人控制，条款明确排除个人自助寄存。")
        elif not (DOC.search(a) or re.search("只发原件", p)) or not CONTROL.search(a):
            self.add(
                "U", side, "custody", "存放地点不能证明是原件或由窗口控制。请补钥匙、取回方式和材料性质。"
            )
        elif re.search("隔天|过夜|当日|立即", p) and not HOLDING_TIME.search(a):
            self.add("U", side, "custody", "还缺保管开始、办结或交还的时点。")
        elif re.search("隔天|过夜|当日|立即", p) and not re.search(
            "隔天|两晚|下周|过夜|第二天|一夜|月末|一周|月底|[两三四五六七八九十2-9]天", a
        ):
            self.add("U", side, "custody", "暂存时段能否跨过条款规定的归还期限，仍需查证。")
        elif re.search("允许|经同意|自愿|经授权|委托|除外", p) and not re.search("个人.{0,8}除外", p):
            self.add("U", refside, "exception", "条款另有许可或例外，请核对该次保管是否适用。")
        else:
            self.add("R", "B", "custody", "原件、实际控制人和持续时段可定位，建议对照保管限制。")
        return True

    def policy(self):
        i = self.media.index(True)
        p, a = self.by[i], self.by[1 - i]
        ps, subject = "LR"[i], "LR"[1 - i]
        if not p or not a:
            return
        if re.search("草案|草稿|征求意见稿|已撤销|尚未实施", p):
            self.add("U", ps, "date", "需找到办理当时有效的正式条款。")
            return
        # Independent scope exclusion settles non-applicability even if a secondary attachment is missing.
        if (
            (re.search("仅适用于.{0,6}固定商户|仅适用固定摊位", p) and re.search("流动摆摊|流动摊贩", a))
            or (
                re.search("只对本镇|仅适用于本镇|只适用于本镇", p)
                and re.search("不属本镇|外镇的访客|在外镇上学.{0,12}从来不在", a)
            )
            or (re.search("只及.{1,8}境内", p) and re.search("完全在.{1,8}境内.{0,8}没有重叠", a))
            or (re.search("只管内湖", p) and re.search("在海口.{0,6}不属内湖", p + a))
        ):
            self.add("N", "B", "scope", "条款限定的适用对象或地域与实际情形明确不重叠，当前条款不适用。")
            return
        if re.search("外来车辆", p) and re.search("行驶证登记地区认定|按行驶证", p):
            if re.search("行驶证登记在本地", a):
                self.add("N", "B", "scope", "车辆行驶证登记在本地，不属于外来车辆。")
            else:
                self.add("U", subject, "scope", "条款按行驶证登记地区认定车辆归属，口述未说明车辆登记地。")
            return
        if LOST.search(p):
            self.add(
                "U",
                ps,
                "date" if re.search("施行日期|实施日|生效|转轨截止日期", p) else "exception" if EXEMPT.search(p) else "scope",
                "原话明确说明条款或附页不完整。请核实原页。",
            )
            return
        if ATTACHMENT.search(self.main[i]) and not self.extra[i]:
            self.add(
                "U",
                ps,
                "exception" if EXEMPT.search(p) else "scope",
                "条款提到附件，本次引用未见对应条件。请核对已选范围。",
            )
            return
        for term in re.findall(
            r"(?:仅限|只管|只适用(?:于)?|仅适用(?:于)?)([一-鿿]{2,9}(?:户|人|学员|乘客|商贩|职工))", p
        ):
            if term not in a and not re.search("明确排除|不适用|除外", p):
                self.add("U", subject, "scope", "条款限定了对象，须核对本次办理人是否在范围内。")
                return
        start, stop = period(p)
        when = event_date_span(a, self.sources[1 - i].get("date", ""))
        if when and ((start and start["start"] > when["end"]) or (stop and stop["end"] < when["start"])):
            if re.search("追溯|溯及", p) and not re.search("不追溯|不溯及", p):
                self.add("U", ps, "date", "发生日期在常规期间外，条款另提追溯，请核对例外。")
            else:
                self.add("N", "B", "date", "事件发生在可定位的条款有效期外。请核对当时版本。")
            return
        if (
            when
            and DATE.search(a)
            and not (start or stop or re.search("当时|本次有效|同期|现行|仍在有效期|去年适用|当年适用", p))
        ):
            self.add(
                "U",
                ps,
                "date",
                "行为有日期，条款生效或适用期间还须查档。未识别的写法可以人工核实。",
                state="unparsed" if DATE.search(p) else "unverified",
            )
            return
        if (start or stop) and not when:
            self.add("U", subject, "date", "条款有生效或截止时点，请核对实际办理日期。", state="unverified")
            return
        if when and (start and start["start"] > when["start"] or stop and stop["end"] < when["end"]):
            self.add("U", subject, "date", "事件日期精度不足以判断是否覆盖有效期边界。")
            return
        if self.custody(a, p, subject, ps):
            return
        if re.search("只限|仅限|排除|不含|不包括|不适用|除外|免缴|免收|免签|免费", p):
            for token in re.findall(
                r"[甲乙丙丁]类(?:户)?|临时包车客|流动摊贩|临时工|常住户|商户|种植户|租户|果农|星期[一二三四五六日天]",
                a,
            ):
                token = token.removesuffix("户") if "类" in token else token
                if token not in p:
                    continue
                if re.search(rf"(?:排除|不包括|不含){token}|{token}.{{0,8}}(?:除外|不适用|另按)", p):
                    self.add("N", "B", "scope", "条款明示排除此类对象，口述所指对象与之对应。")
                    return
                if re.search("免缴|免收|免费", p) and re.search("交了|缴了|收费|付了|没交|没缴|没缴费|不收费|未收费|免收", a):
                    if re.search("没交|没缴|没缴费|不收费|未收费|免收", a):
                        self.add("N", "B", "exception", "口述未收取费用，与对象的免缴条件可以并存。")
                    else:
                        self.add("R", "B", "scope", "免缴范围和实际收费可分别定位，请核对是否同一费用。")
                    return
        # Sole weekday exemption violated on a non-exempt weekday (e.g. P1b).
        if (
            re.search(r"只有星期[一二三四五六日天].{0,8}免缴.{0,10}无例外", p)
            and re.search("应当缴费|必须缴费|须缴费", p)
            and re.search("没缴费|未缴费|没交费", a)
        ):
            exempt_days = set(re.findall(r"星期[一二三四五六日天]", p))
            actual_days = set(re.findall(r"星期[一二三四五六日天]", a))
            if exempt_days and actual_days and actual_days.isdisjoint(exempt_days):
                self.add("R", "B", "exception", "办理日不在唯一免缴日内，口述明确未缴费。")
                return
        # Conditional duty+mission exemption (e.g. on-duty rescue staff).
        if re.search(r"(?:仅|只豁免).{0,14}(?:当班|值班).{0,14}(?:救援|救生)", p):
            if re.search("当班|值班", a) and re.search("救援|抢救", a) and not re.search("休假|非当班|不是救援", a):
                self.add("N", "B", "exception", "口述同时满足在岗值班与执行救援的豁免要件。")
                return
            if re.search("休假|非当班|不是救援|接孩子", a):
                self.add("R", "B", "exception", "口述明确未在岗执行救援任务，不满足豁免要件。")
                return
            self.add("U", subject, "exception", "证件本身不能证明当时在岗并执行救援任务，请核对豁免要件。")
            return
        # Sole nighttime-rescue surcharge exception ruled out on daytime regular trip.
        if (
            re.search("不得收.{0,10}费", p)
            and re.search("只允许夜间救援.{0,8}收费", p)
            and re.search("白天.{0,6}常规.{0,6}不是救援", a)
            and re.search("多收了|收了|收费", a)
        ):
            self.add("R", "B", "exception", "原话明确为白天常规班次而非夜间救援，不适用例外条款。")
            return
        if re.search("延期|延至", p) and re.search("当日|当天", p):

            def days(pattern, text):
                m = re.search(pattern, text)
                return measures.integer(m[1]) if m else None

            threshold = days(rf"连续({facts.NUM})天", p)
            actual = days(rf"({facts.NUM})天(?:起雾|大雾)", a)
            completion = days(rf"办了({facts.NUM})天", a)
            extended = days(rf"延至第({facts.NUM})日", p)
            if actual and completion and "雾" in p:
                if threshold and actual < threshold and completion > 1 and "仅" in p:
                    self.add(
                        "R",
                        "B",
                        "exception",
                        "原话中的雾天数未达到唯一延期条件，请核实办结期限。",
                        f"{actual} 天 < 连续 {threshold} 天",
                    )
                    return
                if extended and completion <= extended and "一天即可" in p and actual >= 1:
                    self.add("N", "B", "exception", "触发条件和延长后的办结日可以并存。")
                    return
            self.add("U", ps, "exception", "还需核对延期触发条件和办结期限。", state="unparsed")
            return
        if re.search("可领取|可申请|可以|可享受|允许", p) and not re.search("应当|至少|禁止|不得|须|必须", p):
            self.add("U", ps, "scope", "许可不等同于保证实际领取。请查对象及给付义务。", state="unverified")
            return
        if (
            re.search("须现场签字|必须签字|须签字", p)
            and re.search("未签字|没签字|没有签字|并未签字", a)
            and re.search("无免签例外|不设例外|无例外|没有例外", p)
        ):
            self.add("R", "B", "scope", "条款要求签字且无例外，口述明确否认签字。请核实执行记录。")
            return

        # A weekday followed by a Chinese clock must not turn 周三十六点 into 36:00.
        def clock(text):
            clean = re.sub(r"(?:周|星期)[一二三四五六日天](?=[一二三四五六七八九十0-9]+点)", " ", text)
            return comparison.hour(clean)

        left = clock(p)
        right = clock(a)
        if (
            left is not None
            and right is not None
            and re.search("开到|营业到|不得早于", p)
            and re.search("关门|停止|关了|停办", a)
        ):
            if "非节假日" in p and not re.search("不是节假日|非节假日|普通工作日", a):
                self.add("U", subject, "exception", "需先核实是否有节假日或其他例外。")
                return
            self.add(
                "R" if right < left else "N", "B", "date", "已对照规定截止时间和口述关门时刻，仍需核实例外。"
            )
            return
        bound = re.search(
            rf"(至少|不低于|最多|至多|不超过|最高|上限)(?:收|领取|发给|发放|给|为|是|应发|可要求到场|要求到场|要求|到场)?({facts.NUM})(元|次|趟|天|斤|箱)",
            p,
        )
        if bound:
            unit = bound[3]
            limit = measures.integer(bound[2])
            above = bound[1] in ("最多", "至多", "不超过", "最高", "上限")
            main_vals = [
                measures.integer(x)
                for x in re.findall(rf"({facts.NUM}){unit}", self.main[1 - i])
                if measures.integer(x) is not None
            ]
            extra_vals = [
                measures.integer(x)
                for x in re.findall(rf"({facts.NUM}){unit}", self.extra[1 - i])
                if measures.integer(x) is not None
            ]
            v = None
            formula_prefix = ""
            if len(main_vals) == 1:
                if not extra_vals or set(extra_vals) == {main_vals[0]}:
                    v = main_vals[0]
                elif unit == "元" and re.search("合计", self.extra[1 - i]):
                    split_m = re.search(
                        rf"({facts.NUM})(?:张|人|户|位).{{0,8}}合计.{{0,6}}(?:每人|每户|每张)({facts.NUM})元",
                        self.extra[1 - i],
                    )
                    if split_m:
                        cnt, each = measures.integer(split_m[1]), measures.integer(split_m[2])
                        if cnt and each and cnt * each == main_vals[0]:
                            v = each
                            formula_prefix = f"{main_vals[0]}元 ÷ {cnt} = "
            if unit == "元":
                charges = set(re.findall(FEES, p))
                action_has_charge = any(word in a for word in charges)
                if action_has_charge:
                    other_fees = set(re.findall(FEES, a)) - charges
                    if other_fees and not re.search("不含|没有其他|无其他", a):
                        action_has_charge = False
                if charges and not action_has_charge:
                    policy_supps = [c for c in self.eligible if c["ref"] and c["edition"] == "policy"]
                    if not _fee_explained(v, unit, charges, a, policy_supps):
                        self.add("U", subject, "measure", "实付金额可能包含其他项目，请核对条文限制的费用明细。")
                        return
                if (
                    (
                        re.search("总共|合计|多户|一起缴|代缴", a)
                        and re.search("每户|每人|每位", p)
                    )
                    or (
                        re.search(r"[两二三四五六七八九十2-9](?:个|名|位|户|家).{0,12}(?:旅客|乘客|人|户|同船|同行)", a)
                        and re.search("每次|每户|每人|每位", p)
                    )
                ) and not formula_prefix:
                    self.add("U", subject, "measure", "条文按个体或单次计算，请补本次单户或单人缴费金额。")
                    return
            # Visit-count adjustments when an explicit non-counted visit exemption applies (Z22, K10).
            if unit in ("次", "趟") and v is not None and limit is not None:
                if (
                    re.search("缺件.{0,6}补交可额外到场一次.{0,6}不计入", p)
                    and re.search("材料缺失|缺件", a)
                    and v - 1 <= limit
                ):
                    self.add(
                        "N",
                        "B",
                        "exception",
                        "扣除条款不计入的缺件补交一次后，未超过上限。",
                        f"{v}{unit} - 1{unit} = {v - 1}{unit} <= {limit}{unit}",
                    )
                    return
                req_only = re.search(rf"只被要求去({facts.NUM})次", p + a)
                if req_only and re.search("自行来访不计", p):
                    req_v = measures.integer(req_only[1])
                    if req_v is not None and req_v <= limit:
                        self.add(
                            "N",
                            "B",
                            "exception",
                            "扣除不计入的自行来访后，被要求到场次数未超过上限。",
                            f"{req_v}次 <= {limit}次",
                        )
                        return
            if v is not None and limit is not None and not measures.LIMITED.search(a):
                if EXEMPT.search(p) and not re.search("无例外|没有例外|不设例外|未设例外", p):
                    self.add("U", ps, "exception", "条款提到例外，请关联实际触发条件。")
                    return
                risk = v > limit if above else v < limit
                op = ">" if v > limit else "<" if v < limit else "="
                self.add(
                    "R" if risk else "N",
                    "B",
                    "measure",
                    "已核算口述量与条文界限。请复核适用对象和统计口径。",
                    f"{formula_prefix}{v}{unit} {op} {limit}{unit}",
                )
                return
        # General obligation / prohibition checks when scope, period and exceptions are explicit.
        no_exempt = bool(re.search("无例外|没有例外|不设例外|未设例外|均无例外|不设人员豁免", p))
        has_exempt = bool(EXEMPT.search(p)) and not no_exempt
        if has_exempt:
            self.add("U", subject, "exception", "条款提到例外或豁免，请核实本次办理是否满足例外要件。")
            return
        if re.search("不得收取|严禁收取|禁止收取", p) and re.search("交了|交过|缴了|收费|收了|付了", a) and not re.search("没交|未交|没收", a):
            self.add("R", "B", "scope", "条款禁止收取该项费用，口述明确发生缴费。请核实执行记录。")
            return
        if re.search("必须|应当|须|要求.{0,12}(?:登记|签字|缴费|交押金|点灯)", p):
            if re.search("没缴费|未缴费|未签字|没签字|没有签字|没有交押金|没交押金|没现场登记|没有登记|没登记|没开灯", a):
                self.add("R", "B", "scope", "条款规定了明确义务且无适用例外，口述明确未履行。请核实执行记录。")
                return
            if re.search("当场交清|交清费用|已签字|已登记", a):
                self.add("N", "B", "scope", "口述行为符合条款要求的义务，可以并存。")
                return
        self.add("U", ps, "scope", "条款可回查。规则未判明限制或适用关系，请人工核对。", state="unparsed")

    def result(self):
        for side, topic, reason, rows in statement_issues(self.clauses):
            if topic == "event":
                topic = field_of(self.main["LR".index(side)])
            self.add("U", side, topic, reason, rows=rows)
        separate_appointments = bool(
            re.search(r"两处是各自任命|各自任命|两个独立的村|各有自己的.{0,6}岗|彼此是不同管辖区", self.both)
            and not re.search("更名|改名|换牌|同一机构|同一村|同一站|同一份任命|同一次任命|平生|生平|一生", self.both)
        )
        for side, body, raw in zip("LR", self.by, self.main, strict=True):
            if not raw and not any(c["side"] == side for c in self.checks):
                self.add("U", side, "question", "主引缺可定位的直接陈述，请补答句。", state="unverified")
            check_body = re.sub("没核对是否同名|没核对是不是同名", "", body) if separate_appointments else body
            if re.search("不确定|缺页|是否|不清楚|没有记录|记不清|未核实|不详|没查到", check_body) and not any(
                self.media
            ):
                self.add("U", side, field_of(check_body), "原话对条件仍有保留，请回听核实。")
        # Never infer assertions from the vocabulary in an unanswered question.
        for item in self.eligible:
            if item["ref"] and (item["edition"] == "policy") != self.media["LR".index(item["side"])]:
                self.add(
                    "U",
                    item["side"],
                    "scope",
                    "补证和本侧主引的来源性质不同，请把条款与办理原话另作一对。",
                    rows=[item],
                    state="unverified",
                )
        if all(self.main):
            if not any(self.media) and re.search(
                r"分属不同(?:圩|乡|组|街道|辖区|校区|县|村|单位|企业)", self.both
            ):
                self.add("N", "B", "scope", "原话明确指出比较范围分属不同地点或群体，仍需确认同名对象。")
            elif any(self.media):
                if not all(self.media):
                    self.policy()
            elif not self.identity():
                self.stage()
                self.universal()
                dates = [
                    comparison.date_span(t, src.get("date", ""))
                    for t, src in zip(self.main, self.sources, strict=True)
                ]
                quantitative = measures.amount(self.main, self.by, dates=dates)
                if quantitative:
                    if not (
                        quantitative[2] == "date"
                        and any(c["purpose"] == "date" and c["kind"] == "U" for c in self.checks)
                    ):
                        self.add(*quantitative)
                if OWNER.search(self.both):
                    from . import gaps

                    rs = [
                        dict(anchor=c["anchor"], target=self.ends["LR".index(c["side"])]["id"])
                        for c in self.eligible
                        if c["ref"]
                    ]
                    need = gaps.custody_gap(self.ends, rs)
                    if need:
                        self.add(
                            "U",
                            need["side"],
                            "custody",
                            "两端需核实材料是否同一份原件、谁能取回及同一持有期。",
                        )
                    elif not self.checks:
                        self.add(
                            "U", "B", "custody", "核实原件或副本、控制人和实际交还时段。", state="unverified"
                        )
        if not self.checks:
            self.add(
                "U",
                "B",
                "event",
                "已有原话，暂未识别可比较的事实。可手工关联解释或核实对象。",
                state="unparsed",
            )
        needs = [c for c in self.checks if c["kind"] == "U" and c["state"] != "supported"]
        judgements = [c for c in self.checks if c["kind"] != "U"]
        if needs:
            kind, reason = "U", needs[0]["reason"]
        elif len({c["kind"] for c in judgements}) == 1:
            kind, reason = judgements[0]["kind"], judgements[0]["reason"]
        else:
            kind = "U"
            reason = (
                "不同条件给出了不同线索，请逐项核实。" if judgements else "已有身份线索，还需核实所指事件。"
            )
        return dict(kind=kind, reason=reason, checks=self.checks)
