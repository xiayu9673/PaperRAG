"""Evidence-bounded comparison hints. Kept separate from the user's judgement."""

from __future__ import annotations

import re

from . import comparison, facts, measures

SUBJECT = re.compile(
    "同名|出生|生于|工号|档案号|任职|履历|调来|调到|调进|转岗|入职|借调|退休|就任|任用|当选|另一位(?!受访者|采访者|访谈员)"
)
MOVED = re.compile("调来|调动|调任|调到|调进|转岗|调职|借调|转到|转任")
DIFFERENT = re.compile(
    "同名不同人|同名异人|两个同名|同名两人|两位同名|不同的两个人|不是同一(?:位|人|个)|并非同一|另一个人|同名的两位"
)
SAME = re.compile("同一位|同一个人|同一人|同一名|就是本人|就是那位")
STAGES = {
    "内部试用": r"内测|内部(?:试用|试行|演练|调试)|试运行|试用|空载|空车|调试|施工车|收银流程|只让职工|一线员工首次登录",
    "对外经营": r"正式.{0,4}营业|对外营业|正式.{0,6}开放|公开.{0,4}售|实际销售|向公众|售票|正式载客|收费载客|公众.{0,4}开放|对顾客|对公众|首次载客|正式接客",
    "申请": r"提交申请|递交申请|第一次申请|递表",
    "批准": r"获批|审批通过|正式批准|批准日",
    "拨付": r"拨付|拨款|拨到村账|拨到集体账|划到村账",
    "到账": r"到账|进账|入账|进村账|划入.{0,6}账户|转进.{0,8}(?:户头|账户)",
    "登记造册": r"登记过|登记在册|登记户数|登记了|登记人数",
    "实际发放": r"实际发(?:放|米|到)|发到手|实际签收",
    "实领": r"实领|实收|实际领到|实际收到|交到本人",
    "开工": r"开工|动工|破土",
    "完工": r"完工|竣工|落成",
}
PROCESSES = [
    {"内部试用", "对外经营"},
    {"申请", "批准"},
    {"拨付", "到账", "实领"},
    {"开工", "完工"},
    {"登记造册", "实际发放"},
]
OPENING = re.compile("开门|开始|开通|开行|试用|运营|启用|营业|正式开放|首次|头一次|第一次")
OWNER = re.compile(
    "原件|原本|正本|原证|复印件|保管|代收|寄存|扣留|留存|暂存|铁柜|抽屉|拿着|存放|控制权|取回|钥匙"
)
DOC = re.compile("正本|原本|原件|原证|原契")
CONTROL = re.compile(
    r"只.{0,7}(?:经办|职员|人员|窗口|办事员).{0,7}(?:手|钥匙|能|拿)|(?:办事员|窗口|经办人|值班人员|工作人员).{0,12}(?:收走|拿钥匙|扣着|扣留|留在|保管|锁在)|钥匙在.{0,5}(?:办事员|工作人员|经办人)|交给.{0,8}窗口|必须请.{0,5}开锁|拒绝归还"
)
SELF = re.compile(r"自助.{0,9}(?:柜|寄存)|个人寄存柜|自己.{0,4}(?:取回|钥匙)|钥匙在我")
HOLDING_TIME = re.compile("一周|两晚|隔天|[两三四五六七八九十0-9]天|月底|月末|下周|过夜|第二天|好几天|一夜")
DISPUTE = re.compile("没签收|没拿到|没领到|没有领|没有签|未领|未签|从未收到|从未拿|没有收到")
EXEMPT = re.compile("豁免|除外|免收|免缴|不适用|排除|例外|免签")
ATTACHMENT = re.compile("附录|附页|附件|附表|附则|名单见|另列|见表|但书|详见")
LOST = re.compile("缺页|缺失|遗失|未附|缺了|缺少附|缺第二页|缺一页")
DATE = re.compile(r"(?:19|20)\d{2}年|[一二][〇零一二三四五六七八九]{3}年|去年|今年|前年|明年")


def phases(text):
    clean = re.sub(
        r"(?:并非|不算|不是指|不是|不含|不包括|未曾|尚未|不指|而非|没有|没向|还没)[^，。；\n]*", "", text
    )
    return {k for k, v in STAGES.items() if re.search(v, clean)}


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
    for (side, _), items in grouped.items():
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
            yield side, "question", "只见提问，尚未见对应答句。请回听或补查回答。", items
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
        rf"(?:自|从)({comparison.DATE.pattern})(?:起)?(?:开始)?(?:按|适用|实行|执行|施行|生效|办理)", text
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
        if re.search(
            "是否为同一|未能确认|指代不明|没(?:有)?留下.{0,12}(?:工种|职业|单位)|另有同名|另有一名|有两位同名|有两个同名",
            self.both,
        ):
            self.add("U", "B", "identity", "同名人数不代表两句分别指向不同人，请核对岗位、编号及任职时间。")
            return True
        if DIFFERENT.search(self.both) and SAME.search(
            re.sub(r"不是同一(?:位|人|个)|并非同一人", "", self.both)
        ):
            self.add("U", "B", "identity", "同人与异人都有明确说法，需查两处各自所指。")
            return True
        if DIFFERENT.search(self.both) or (
            re.search("另一位|二人曾|两人同时", self.both) and all("工号" in t for t in self.by)
        ):
            self.add("N", "B", "identity", "有明确的异人说明，同名不能据此合并。")
            return True
        if re.search("编号复用|工号复用|重新编号|借用编号|换过编号", self.both):
            self.add("U", "B", "identity", "编号有复用或制度变化，需补当时单位和人员表。")
            return True
        system = bool(re.search("同一套|同一编号|全系统|统一编号", self.both))
        numbers = [
            set(
                re.findall(
                    r"(?:工号|档案号|履历号|档案终身号)(?:也?是|为)?([一-鿿]?[a-zA-Z\d零一二三四五六七八九十甲乙丙丁]{1,15})",
                    t,
                )
            )
            for t in self.by
        ]
        if system and all(len(n) == 1 for n in numbers) and numbers[0].isdisjoint(numbers[1]):
            self.add("N", "B", "identity", "同一编号制度下标识不同，需确认是否曾改号。")
            return True
        same = bool(SAME.search(self.both) and not re.search("是否|不一定|无法确认|不清楚", self.both)) or (
            system and bool(numbers[0] & numbers[1])
        )
        if numbers[0] & numbers[1] and re.search("终身|从.{1,8}调来|正式调任", self.both):
            same = True
        if same and all(re.search("生于|出生", t) for t in self.main):
            dates = [comparison.date_span(t) for t in self.main]
            if all(dates) and disjoint(*dates):
                self.add("T", "B", "identity", "有人物对应原话，出生时间不重叠，请核验履历和历法。")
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
        self.add("U", "B", "identity", "两端有身份连续线索，继续核对事件和时点。", state="supported")
        return False

    def stage(self):
        if not OPENING.search(self.both) and not (
            SUBJECT.search(self.both) or any(phases(t) for t in self.by)
        ):
            return
        groups = [phases(t) or phases(self.main[i]) for i, t in enumerate(self.extra)]
        if any(
            re.search("内部|内测|空载|调试|演练", s) and re.search("对外|载客|售票|营业", s)
            for s in self.extra
        ) and any(len(g) != 1 for g in groups):
            self.add(
                "U", "B", "stage", "补证同时提到多个阶段，请分开指定两端各指哪一步。", state="unverified"
            )
            return
        dates = [
            comparison.date_span(t, src.get("date", ""))
            for t, src in zip(self.main, self.sources, strict=True)
        ]
        if re.search("去年|今年|前年|明年", self.both) and not all(dates):
            self.add("U", "B", "date", "相对时间要分别绑定两份访谈的日期。")
            return
        if all(len(g) == 1 for g in groups):
            a, b = [next(iter(g)) for g in groups]
            if a != b and any({a, b} <= p for p in PROCESSES):
                self.add("N", "B", "stage", f"一端说{a}，另一端说{b}。不同环节的日期可以并存。")
                return
        unique = all(
            re.search("第一次|第一笔|首次|头一次|第一轮|首批|唯一|正式退休|正式入职|退休获批", t)
            for t in self.by
        )
        same = (all(len(g) == 1 for g in groups) and groups[0] == groups[1]) or (
            all(re.search("退休获批|正式退休|首次正式入职|首次任用|正式入职|首次退休", t) for t in self.by)
            and bool(
                SAME.search(self.both)
                or any(c["purpose"] == "identity" and c["state"] == "supported" for c in self.checks)
            )
        )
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
            elif OPENING.search(self.both) or SUBJECT.search(self.both):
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
        if not (OWNER.search(a) and re.search("保管|扣留|留存|留置|交还|暂存|代收", p)):
            return False
        if not re.search("不得|不准|禁止|严禁|须|必须|只许", p):
            self.add(
                "U",
                refside,
                "scope",
                "请核对条款是否明确禁止保管、规定归还或仅说明可以暂存。",
                state="unparsed",
            )
        elif (
            re.search("原件.{0,8}(?:当场退|就还|退给|已还|即还|已退|当场交还)", a)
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
        elif not DOC.search(a) or not CONTROL.search(a):
            self.add(
                "U", side, "custody", "存放地点不能证明是原件或由窗口控制。请补钥匙、取回方式和材料性质。"
            )
        elif not HOLDING_TIME.search(a):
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
        if LOST.search(p):
            self.add(
                "U",
                ps,
                "exception" if EXEMPT.search(p) else "scope",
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
        when = comparison.date_span(a, self.sources[1 - i].get("date", ""))
        if when and ((start and start["start"] > when["end"]) or (stop and stop["end"] < when["start"])):
            if re.search("追溯|溯及", p) and not re.search("不追溯|不溯及", p):
                self.add("U", ps, "date", "发生日期在常规期间外，条款另提追溯，请核对例外。")
            else:
                self.add("N", "B", "date", "事件发生在可定位的条款有效期外。请核对当时版本。")
            return
        if (
            when
            and DATE.search(a)
            and not (start or stop or re.search("当时|本次有效|同期|现行|仍在有效期", p))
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
                if re.search("免缴|免收|免费", p) and re.search("交了|缴了|收费|付了", a):
                    if re.search("没交|没缴|不收费|未收费|免收", a):
                        self.add("N", "B", "exception", "口述未收取费用，与对象的免缴条件可以并存。")
                    else:
                        self.add("R", "B", "scope", "免缴范围和实际收费可分别定位，请核对是否同一费用。")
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
            re.search("须现场签字|必须签字", p)
            and re.search("未签字|没签字|没有签字", a)
            and "无免签例外" in p
        ):
            self.add("R", "B", "scope", "条款要求签字，口述明确否认签字。请核实执行记录。")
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
            rf"(至少|不低于|最多|不超过|最高|上限)(?:收|领取|发给|发放|给|为|是|应发|可要求到场|要求到场|到场)?({facts.NUM})(元|次|天|斤|箱)",
            p,
        )
        if bound:
            if bound[3] == "元":
                charges = set(
                    re.findall("材料费|工本费|验收费|手续费|登记费|押金|服务费|站务费|运费|学费", p)
                )
                if charges and not any(word in a for word in charges):
                    self.add("U", subject, "measure", "实付金额可能包含其他项目，请核对条文限制的费用明细。")
                    return
                if re.search("总共|合计|多户|一起缴|代缴", a) and re.search("每户|每人|每位", p):
                    self.add("U", subject, "measure", "条文按个体计算，请补本次单户或单人缴费金额。")
                    return
            values = re.findall(rf"({facts.NUM}){bound[3]}", a)
            v = measures.integer(values[0]) if len(values) == 1 else None
            limit = measures.integer(bound[2])
            if v is not None and limit is not None and not measures.LIMITED.search(a):
                above = bound[1] in ("最多", "不超过", "最高", "上限")
                if EXEMPT.search(p) and not re.search("无例外|没有例外|不设例外", p):
                    self.add("U", ps, "exception", "条款提到例外，请关联实际触发条件。")
                    return
                risk = v > limit if above else v < limit
                op = ">" if v > limit else "<" if v < limit else "="
                self.add(
                    "R" if risk else "N",
                    "B",
                    "measure",
                    "已核算口述量与条文界限。请复核适用对象和统计口径。",
                    f"{v}{bound[3]} {op} {limit}{bound[3]}",
                )
                return
        self.add("U", ps, "scope", "条款可回查。规则未判明限制或适用关系，请人工核对。", state="unparsed")

    def result(self):
        for side, topic, reason, rows in statement_issues(self.clauses):
            if topic == "event":
                topic = field_of(self.main["LR".index(side)])
            self.add("U", side, topic, reason, rows=rows)
        for side, body, raw in zip("LR", self.by, self.main, strict=True):
            if not raw and not any(c["side"] == side for c in self.checks):
                self.add("U", side, "question", "主引缺可定位的直接陈述，请补答句。", state="unverified")
            if re.search("不确定|缺页|是否|不清楚|没有记录|记不清|未核实|不详|没查到", body) and not any(
                self.media
            ):
                self.add("U", side, field_of(body), "原话对条件仍有保留，请回听核实。")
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
                quantitative = measures.amount(self.main, self.by)
                if quantitative:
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
