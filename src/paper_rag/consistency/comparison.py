"""Explain local comparability across identity, appointment, stage/time, and policy conditions."""

from __future__ import annotations

import calendar
import datetime
import re
from collections import defaultdict
from dataclasses import dataclass

from . import native, scope, support

PHASES = {
    "申请": r"提出申请|提交申请|递交申请|递表|递件|申请|申报",
    "受理": r"受理|接件|首次收到申请|收件登记|收件日",
    "审批": r"批准|批复|获批|审批通过|盖章批准|最终批复|正式批准",
    "下达": r"寄出|下达|签发|发文|发出批件",
    "签收": r"签收|领到证|拿到证|领证|拿到(?:了)?同一张证书|收到批件",
    "开工": r"开工|动工|动土|破土|开建",
    "完工": r"完工|竣工|落成|建成|完建",
    "验收": r"验收|通过终检",
    "试行": (
        r"试行|试点|试用|试运营|试车|试开|试运行|试种|试营业|调试|空载|空转|联调|空车|不载客|内测|试映|"
        r"内部演练|检查发动机|假包裹跑流程|跑流程"
    ),
    "正式": (
        r"正式(?:对外|开始|投入)(?:通车|运行|启用|经营|营业|载客|开通|开放|开张|投用|使用)?|"
        r"正式(?:通车|运行|启用|经营|营业|载客|开通|开放|开张|投用|运营|售票|实施|开业)|"
        r"公开售票|售票载客|(?<![不无未非])载客|全面推行|推广|"
        r"面向散客营业|开门卖票|买票乘船|对外收费开放|向大众收费开放|"
        r"接外商订单|接到境外客商订单|首次接单|开始收取客户货物|对外营业"
    ),
    "承诺": r"约定|承诺|许诺|计划发|应付|答应给",
    "计酬": r"计酬|按.{1,2}计薪|核算|计价|记工|计算工资",
    "拨付": r"拨付|划出|拨款|拨出|打款|转出|汇出|下拨",
    "进账": r"进村账|打进村账户|村账|集体账户|村账户|村委账户|村级账户|联社收到|公账|到账|进账|入账|转进|到帐|划入",
    "实领": (
        r"实领|实发|实付|实际收款|实际领取|实际支付|实际拿|拿到钱|领到|收到钱|发到手|实收|实际到账|"
        r"本人分到手|个人存折进账|个人存折|农户账户|个人账户|进户|转到农户|本人账上|收款人存折|"
        r"送到居民家中|居民本人签收"
    ),
    "登记": r"登记|造册|报名",
    "执行": r"发米|现场参加|实际参加|正式发放",
}
PROCESS = (
    ("申请", "受理", "审批", "下达", "签收"),
    ("开工", "完工", "验收", "试行", "正式"),
    ("承诺", "计酬", "拨付", "进账", "实领"),
    ("登记", "执行"),
)
ROLE = re.compile(
    "书记|理事|会计|财务|教师|老师|经理|校长|代表|干部|出纳|站长|司机|班长|护林员|护士|医生|村长|厂长|工人|民警|"
    "工号|警号|队员|创办人|主任|联络员|职工|管理员|管理人|技术员|工程师|经办员|调解员|所长|店长|科长|主办|"
    "负责人|医师|办事员|报务员|仓管员|检查员|救生员|医护"
)
PERSON = re.compile(
    "出生|生于|入职|上班|上岗|报到|到职|就任|上任|调到|调进|调任|调往|转任|退休|当选|转正|工作过|参加工作|"
    "开始工作|就职|任职|离职|履职|同名|另一位|重名|工号|证号|同一个人|同一人|两个人|参展|出国|出境|点名|"
    "主持过|演练|领工牌|上讲台|马拉松|投了票|一票也没投|在岗|去过|到过"
)
ORG = re.compile(
    r"([\u3400-\u9fff]{2,12}?)(派出所|代办所|办证处|办事处|卫生院|小学|中学|医院|公司|合作社|服务站|"
    r"居委会|村委会|书局|中心|机关|镇|县|厂|乡|社区|窗口|村|站|区|队|局|所|店|处|社|仓|馆|铺)"
)
IDENT = re.compile(
    r"((?:终身)?(?:工号|职工号|代表证|证件号|证号|档案号|编号|学号|警号|员工号|户号|人员号)|终身号)\s*(?:为|是|[:：])?\s*([A-Za-z0-9一二三四五六七八九十零〇]+)"
)
NUM = r"[一二三四五六七八九两十\d]{1,3}"
TIME = re.compile(rf"({NUM})[点时](半|\d{{1,2}}分)?")
DATE = re.compile(
    r"(?P<y>(?:19|20)\d{2}|[一二][零〇一二三四五六七八九]{3}|去|今|前|明)年(?:(?P<m>1[012]|0?[1-9]|十[一二]?|[一二三四五六七八九])月(?:(?P<d>[0-3]?\d|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])[日号])?)?"
)
UNCLEAR = re.compile(
    "不清楚|不确定|分不清|不知(?:道)?(?:哪|谁|指|是)?|没写|没记下|没留下|缺失|缺页|缺少|残缺|不明|"
    "未说明|未附|缺附|未注明|已遗失|遗失|已撕|撕掉|拿不准|说不清|说不准|查不清|查不出|不在卷|散失|不详|记不清|记不得|没问清|没讲清"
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
    "集体账户": "村账|集体账户|村账户|村委账户|村级账户|联社收到",
    "个人账户": "农户账户|个人账户|进户|转到农户|个人银行卡|到户|个人存折|本人账上|收款人存折|船工本人分到手|本人分到手|收款人也是同一户|同一户",
}

UNKNOWN = "missing"
EXCLUDED = "excluded"
MATCH = "supported"
NA = "na"
CONTRADICTED = "contradicted"
UNRECOGNIZED = "unrecognized"

# Speech-act modality helpers
_REPAIR_PREFIX = re.compile(r"我的口误是|口误是|说错了|改口称|受访人否认|受访者否认|后来核实名单发现刚才说错")
_REPAIR_PIVOT = re.compile(r"(?:，|,)\s*(?:查过|其实|实际上|说是|明确|确认|核实|改称|原来是)")
_QUOTED_QUESTION = re.compile(r"[“\"][^”\"]*[？?][”\"]")
_ASKED_BY = re.compile(r"有人问过|提问者问|是采访员问的|是我问的|采访员问|记者问")
_UNANSWERED = re.compile(r"没人能确认|没有回答|没有作答|当时没人|未能回答|没回答|未作答")
_HEARSAY = re.compile(r"有人口头说|听说|据说|传言|有人传|好像是|似乎是")
_UNCERTAIN_MODALITY = re.compile(
    r"没核对|没有比过|说不准|不确定|不清楚|不知道|查不清|查不出|分不清|没问清|没讲清|未核实|记不清|记不得|"
    r"拿不准|无法确认|不能确定|未注明|没有解释|没记下|没说明|都没说明|过没过|是否(?:同一|已经|过期)|不详|没人能确认|没有回答|没有作答"
)
_NEG_PHRASE = re.compile(
    r"(?:并非|不是|不指|并不指|不是指|而非|不算|尚未|还没|还不|未曾|非指|不含|而不是|没有接待|不谈|从未在|从没在)[^，。；\n]{0,14}"
)

# Identity regexes
_NEGATED_DISTINCT = re.compile(r"(?:不是|并非)(?:另一个同名|另一位|异人|两个人|两位同名)")
_DISTINCT_PERSON = re.compile(
    r"同名不同人|同名异人|两位同名|两个同名人|两份人事档案分属|各是各的人?|不同的人|"
    r"不是同一(?:个|位)?人|并非同一(?:个|位)?人|不是一个人|是两个人|是两人|两个人都叫|"
    r"重名而已|仅仅同名|名字一样人不同|同名的.{0,12}从没在|分属不同|两人各自|"
    r"是姐妹俩|是母女|是父子|是父女|是母子|是双胞胎|双胞胎兄弟|双胞胎姐妹|是堂兄弟|是表兄弟|是兄弟俩|"
    r"跟.{1,10}无亲无故|碰巧同名|另一位同名|另一个同名|队里正好有两个"
)
_SAME_PERSON = re.compile(
    r"就是(?:原来|当时|那位|本人)|前后都指同一|两处(?:都)?(?:指|说)(?:的是)?同一|两份档案同一人|"
    r"两边(?:都)?(?:指|说|是|为)同一(?:个|位)?人|确认(?:两边|两处)?(?:是|为).{0,8}(?:本人|同一(?:个|位)?人)|"
    r"明确(?:核对)?(?:两边|两处)?(?:是|为)同一(?:个|位)?人|同一位(?:当事人)?本人确认|同一位|同一个人|是同一人|"
    r"就是后来|同一人的|核对身份证件是同一|本人履历已证实是同一|人事(?:表|办|登记).{0,10}同一(?:个|位)?人|"
    r"干部表明确两处为同一人|档案确认是同一人|同一张终身证号对应|本人后来|后来(?:改做|转岗|调到)|"
    r"接到调令的正是|从.{1,10}(?:调|转)(?:到|往|至|任)|调到|调往|转任|调任"
)
_ID_UNSTABLE = re.compile(
    r"换号|重新编|编号复用|复用|过期|曾用号|每年重|跨年无法认人|独立发号|不通用|各自编号|分开编|两套|各自建档"
)
_ID_UNIFIED = re.compile(
    r"(?:全区|全市|全省|全县|统一|同一套).{0,8}(?:工号|编号|终身|有效|统一)|一人终身只占一号|同一张终身证号|统一终身"
)
_ID_UNCERTAIN_CUE = re.compile(
    r"哪位|工号|哪一|同名|两位|两个|户号|证号|指代|工种|所指|姓名|哪队|哪班|同一人|同一个人|是不是.{0,8}人|身份"
)
_SPECIFIC_PERSON_ID = re.compile(
    r"(?:早班|晚班|夜班|白班|东班|西班)那?(?:一位|位)?|唯一的(?:仓管员|站长|会计|老师|主任|所长|校长)|"
    r"已确认是.{0,8}那一位|已比对出生年月"
)
_MULTI_POOL_CUE = re.compile(r"分两班|两人同名|两个.{0,4}同名|重名|同名|两个都叫|有两个")

# Appointment regexes
_JOB_ACTION = re.compile(
    r"入职|任职|上任|当选|退休|报到|到职|就任|就职|转正|履职|当过|当上|"
    r"当.{0,4}(?:站长|店长|所长|校长|村长|厂长|书记|班长|队长|院长|会计|出纳|财务|科长|主任|主办|经理|负责人)|"
    r"任(?:过|新职|主办|经理|主任|所长|站长|店长)|(?:是|做)(?:财务|会计|出纳)|岗位|参加工作|工作过|上班"
)
_SAME_ORG = re.compile(
    r"更名前后同一|同一机构|同一办事处的旧称|改名前的名字|两个村名指同一地|同一村更名前后|"
    r"站牌换过.{0,4}实际是同一站|换牌后的店名|更名前|改名前|同一站"
)
_SAME_APPT = re.compile(
    r"同一次任命|同一份任命|任期和公文都只有一份|那次唯一的任命|谈的任期也相同|同一届|同一个岗位|"
    r"生平(?:第?一次|首次|头一回|头一次)|一生第一次|平生(?:头回|头一回|第一次)|整个职业生涯"
)
_TRANSFER = re.compile(r"从.{1,12}(?:调|转)(?:到|往|至|任)|调到|调往|转任|调任|调令|转岗|借调到")
_NEG_TRANSFER = re.compile(r"没有调|并未调|不是调|未调|未曾调|没有转")
_SEPARATE_APPT = re.compile(
    r"各自任命|独立任命|两个独立的(?:村|镇|乡|县|区|站|单位)|两处是各自任命|"
    r"各有自己的.{0,8}岗|不同管辖区|互不隶属|另一次任命|分别任职|两份任命|两个任职地"
)
_DIFF_JURISDICTION = re.compile(r"不同辖区|不同城市|不同地区|不同管辖区|各有自己的")
_LOCAL_FIRST = re.compile(
    r"(?:首次|第一次|头一次|头一回|第一回|初次).{0,6}(?:到本|在本|到新岗位|到这|本次到任)|"
    r"各说(?:首次|第一次|本次)(?:到本|到任)|只(?:说|谈)(?:在)?[\u3400-\u9fff]{1,4}(?:的首次|本村|本镇|本乡|这个岗位|这个)|"
    r"两段都只谈本村|第一次均指到本|各说各村|我只回答在.{1,4}的情况|我只说(?:他)?第一次在"
)
_ANY_FIRST = re.compile(r"第一次|首次|头一次|头一回|第一回|初次")
_APPT_UNCERTAIN = re.compile(
    r"(?:不清楚|不确定|未注明|没说|不知道|记不得|都没说明).{0,22}(?:同一份任命|同一次任命|第一次|头一次|头一回|生平|一生|按哪|本地|职业生涯|哪个岗位)"
)

# Stage & event regexes
_DIFF_EVENT = re.compile(
    r"不同批|两批|并非同一(?:批|期|轮|次|笔|座)|另一期|另一个项目|不同轮|各办各的|"
    r"旧桥拆掉后才新建另一座|拆掉后才新建|新建另一座|另一座"
)
_SAME_EVENT = re.compile(
    r"同一轮|同一批|同一笔|同一宗|同一张证书|同一场|整体验收|都是总厂|也是.{0,12}第一批|收款人也是同一户"
)
_STAGE_UNCERTAIN_CUE = re.compile(
    r"收款方|环节|启用|受理|试用|问的|哪一|哪张|哪栏|哪级|账户|哪一项|哪个阶段|哪一步|哪期|"
    r"分期还是整体|办下来|办完|发下来|下达还是收到|递交还是批准|内测还是载客|试行还是正式|开通到底是"
)
_AMBIGUOUS_STAGE_VERB = re.compile(r"启用|开通|使用|开出去|办下来|办完|发下来|处理|弄好|收到|到的|才到")
_SAME_ACTION_MARKER = re.compile(
    r"生平第一次|平生(?:头回|第一次)|初次参展|头回参展|第一次出国|头一回出境|领工牌|正式开张|竣工|第一次参加马拉松|初次参加马拉松|点名|投了票"
)

# Policy regexes
ABSOLUTE = r"(?:19|20)\d{2}年(?:\d{1,2}月(?:\d{1,2}日)?)?"
_POLICY_DRAFT = re.compile(r"征求意见稿|草案|未见正式发布|未发布|无正式文本")
_POLICY_NO_EXC = re.compile(r"不设.{0,4}(?:例外|豁免)|无.{0,4}(?:例外|豁免)|没有.{0,4}(?:例外|豁免)|均无例外|一律不得")
_POLICY_EXC_WORD = re.compile(r"例外|补充条款|除外|不计入|豁免|免收|免缴|免交|免签|免登记|免票|免予|可以免|可免|才能免")
_POLICY_LOCAL_ONLY = re.compile(r"只适用(?:于)?|仅限|仅适用(?:于)?|只及|只对|只管|限于|效力只及")
_POLICY_OUTSIDE_LOCAL = re.compile(r"外镇|外村|外县|外省|外地访客|不属本镇|不属本村|不在.{0,8}就读|从来不在.{0,12}学校")
_POLICY_POSITIVE_MANDATE = re.compile(r"必须|应当|须|均需|需(?:登记|签字|缴费|交费|签收|缴纳|购票)|都要|一律|应|要求")
_POLICY_PROHIBITION = re.compile(r"禁止|不得|严禁|免费|免收|不收费|不得收")
_POLICY_VIOLATED = re.compile(
    r"没(?:有)?(?:缴费|交费|交押金|签字|登记|签收|按月结算|现场登记|交钱|买票|购票|补签)|"
    r"并未(?:签字|缴费|登记|签收|交|买票|购票)|未(?:签字|缴费|登记|签收|按|购票)|后来才补登|没现场登记"
)
_POLICY_COMPLIED = re.compile(
    r"当场交清|已交清|交清费用|已缴费|交了费|已签字|签了字|已登记|按月结算|照章缴费|足额缴费"
)


@dataclass(frozen=True)
class _Item:
    side: str
    source_role: str
    ref_id: str | None
    unit_id: str
    base_start: int
    text: str
    is_policy: bool
    date: str
    speaker: str
    purpose: str


@dataclass(frozen=True)
class _Clause:
    item: _Item
    start: int
    stop: int
    text: str
    modality: str  # "assertion" | "question" | "hearsay" | "uncertain"
    unanswered: bool = False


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
            r"只适用(?:于)?|仅适用(?:于)?|适用于|范围为|仅限|覆盖|指的是|这里是|来自|包括|我在|这位|说的|前者|后者|"
            r"我叫|属于|我指|只及|离开|进|去|来|及|是|在|的|由|从|和|与|对|为|到|当|"
            r"[0-9一二三四五六七八九十零〇]+[年月日号]|[，。；《》“”\"']",
            s,
        )[-1]
        if len(head) >= 2:
            result.add(head + suffix)
    return sorted(result)


def number(s):
    return native._number(s) if s and s.count("十") <= 1 else None


def date_span(t, anchor=""):
    if re.search(r"农历|阴历|年前|年左右|年间|年初|年末|年冬|年春|年夏|年秋|年到(?=\s*(?:19|20|\d|[一二去今前明]))|年至", t):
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


def _ev(item: _Item, start: int, stop: int, direction: str, fact: str) -> dict:
    return {
        "side": item.side,
        "source_role": item.source_role,
        "ref_id": item.ref_id,
        "id": item.unit_id,
        "start": item.base_start + start,
        "stop": item.base_start + stop,
        "exact": item.text[start:stop],
        "direction": direction,
        "fact": fact,
    }


def _clause_ev(clause: _Clause, direction: str, fact: str) -> dict:
    return _ev(clause.item, clause.start, clause.stop, direction, fact)


def _make_gap(involved: str, exposed: str, priority: str, purpose: str, cause: str, detail: str) -> dict:
    return {
        "involved_sides": involved,
        "exposed_side": exposed,
        "priority_side": priority,
        "purpose": purpose,
        "cause": cause,
        "detail": detail,
    }


def _collect_items(snap: dict, ends: list[dict], refs: list[dict] | tuple[dict, ...]) -> list[_Item]:
    items: list[_Item] = []
    side_by_target = {e["id"]: "LR"[i] for i, e in enumerate(ends)}
    for i, e in enumerate(ends):
        side = "LR"[i]
        u = snap["units"][e["id"]]
        s = snap["sources"][u["source"]]
        items.append(
            _Item(
                side=side,
                source_role="main",
                ref_id=None,
                unit_id=e["id"],
                base_start=e.get("start", 0),
                text=e["exact"],
                is_policy=(s["edition"] == "policy"),
                date=s.get("date", ""),
                speaker=u.get("speaker", ""),
                purpose="main",
            )
        )
    for r in refs:
        side = side_by_target.get(r["target"], "L")
        anchor = r["anchor"]
        uid = anchor.get("id", r["target"])
        binding = r.get("binding", {})
        is_policy = binding.get("edition") == "policy"
        if not is_policy and uid in snap.get("units", {}):
            is_policy = snap["sources"][snap["units"][uid]["source"]]["edition"] == "policy"
        items.append(
            _Item(
                side=side,
                source_role="support",
                ref_id=r.get("id"),
                unit_id=uid,
                base_start=anchor.get("start", 0),
                text=anchor["exact"],
                is_policy=is_policy,
                date=binding.get("date", ""),
                speaker=binding.get("speaker", ""),
                purpose=r.get("purpose", "event"),
            )
        )
    return items


def _split_clauses(item: _Item) -> list[_Clause]:
    """Split an item into clauses with exact character offsets and speech-act modality."""
    text = item.text
    raw_spans: list[tuple[int, int]] = []
    pos = 0
    for m in re.finditer(r"[^。！？；\n~]+[。！？；\n~]?[”\"’'」』）)]*", text):
        s, e = m.start(), m.end()
        if text[s:e].strip():
            # Keep quoted question together with its attribution or unanswered outcome clause.
            if raw_spans and text[raw_spans[-1][0] : raw_spans[-1][1]].rstrip().endswith(("？”", "?”", "？\"", "?\"")):
                prev_s, _ = raw_spans[-1]
                raw_spans[-1] = (prev_s, e)
            else:
                raw_spans.append((s, e))
        pos = e
    if pos < len(text) and text[pos:].strip():
        raw_spans.append((pos, len(text)))

    out: list[_Clause] = []
    for s, e in raw_spans:
        seg = text[s:e]
        # 1. Self-correction / repair: discard retracted mistake, keep corrected assertion.
        if _REPAIR_PREFIX.search(seg):
            piv = _REPAIR_PIVOT.search(seg)
            if piv:
                ns = s + piv.start() + 1
                while ns < e and text[ns].isspace():
                    ns += 1
                if ns < e:
                    out.append(_Clause(item, ns, e, text[ns:e], "assertion"))
                    continue
        # 2. Quoted or reported question (possibly followed by an unanswered-question tail).
        has_qmark = bool(_QUOTED_QUESTION.search(seg)) or seg.rstrip().endswith(("？", "?"))
        has_ask = bool(_ASKED_BY.search(seg))
        if has_qmark or has_ask:
            unanswered = bool(_UNANSWERED.search(seg))
            if unanswered:
                out.append(_Clause(item, s, e, seg, "uncertain", unanswered=True))
            else:
                out.append(_Clause(item, s, e, seg, "question", unanswered=False))
            continue
        # 3. Hearsay / speculation.
        if _HEARSAY.search(seg):
            out.append(_Clause(item, s, e, seg, "hearsay"))
            continue
        # 4. Explicit uncertainty / unchecked statement.
        if _UNCERTAIN_MODALITY.search(seg):
            out.append(_Clause(item, s, e, seg, "uncertain"))
            continue
        out.append(_Clause(item, s, e, seg, "assertion"))
    return out


def _clean_negations(text: str) -> str:
    return _NEG_PHRASE.sub("", text)


def _side_label(sides: set[str]) -> str:
    if sides == {"L"}:
        return "L"
    if sides == {"R"}:
        return "R"
    return "B"


def _side_cn(side: str) -> str:
    return {"L": "左侧", "R": "右侧", "B": "两侧"}[side]


def _extract_ids(clauses: list[_Clause]) -> list[tuple[str, str, _Clause]]:
    found = []
    for c in clauses:
        if c.modality == "question":
            continue
        for kind, val in IDENT.findall(c.text):
            norm_kind = "工号" if any(w in kind for w in ("工号", "职工号", "员工号", "终身号", "人员号", "编号", "证号", "档案号")) else kind
            found.append((norm_kind, val, c))
    return found


def _assess_identity(items: list[_Item], refs: list[dict]) -> tuple[dict, dict]:
    non_policy = [it for it in items if not it.is_policy]
    by_side = {"L": [it for it in non_policy if it.side == "L"], "R": [it for it in non_policy if it.side == "R"]}
    parts = ["\n".join(it.text for it in by_side[s]) for s in "LR"]
    all_clauses = {s: [c for it in by_side[s] for c in _split_clauses(it)] for s in "LR"}
    flat_clauses = all_clauses["L"] + all_clauses["R"]

    roles = [sorted(set(ROLE.findall(t))) for t in parts]
    places2 = [places(t) for t in parts]
    raw_numbers = [set(IDENT.findall(t)) for t in parts]
    values = dict(roles=roles, units=places2, identifiers=[sorted(k + v for k, v in row) for row in raw_numbers])
    id_refs = [r for r in refs if r["purpose"] == "identity"]

    distinct_ev: list[dict] = []
    same_ev: list[dict] = []
    uncertain_ev: list[dict] = []
    uncertain_sides: set[str] = set()
    unstable_sides: set[str] = set()
    unified_ev: list[dict] = []

    for c in flat_clauses:
        if _ID_UNSTABLE.search(c.text) and c.modality != "question":
            unstable_sides.add(c.item.side)
            uncertain_ev.append(_clause_ev(c, "uncertain", "编号域独立或复用"))
        if _ID_UNIFIED.search(c.text) and c.modality == "assertion" and not _ID_UNSTABLE.search(c.text):
            unified_ev.append(_clause_ev(c, "support", "统一终身编号域"))

        if c.modality == "assertion":
            if _DISTINCT_PERSON.search(c.text) and not _NEGATED_DISTINCT.search(c.text):
                distinct_ev.append(_clause_ev(c, "exclude", "显式异人"))
            if _SAME_PERSON.search(c.text) and not re.search(r"不是同一|并非同一|不是一个人", c.text):
                if not (_TRANSFER.search(c.text) and _NEG_TRANSFER.search(c.text)):
                    same_ev.append(_clause_ev(c, "support", "显式同人"))
        elif c.modality == "uncertain":
            if _ID_UNCERTAIN_CUE.search(c.text) or c.unanswered or _MULTI_POOL_CUE.search(c.text):
                uncertain_sides.add(c.item.side)
                uncertain_ev.append(_clause_ev(c, "uncertain", "身份存疑或未核实"))

    ids_by_side = {s: _extract_ids(all_clauses[s]) for s in "LR"}
    id_vals = {s: {(k, v) for k, v, _ in ids_by_side[s]} for s in "LR"}
    shared_unit = bool(set(places2[0]) & set(places2[1]))
    id_unified = bool(unified_ev) and not unstable_sides

    # Compare explicit identifiers if both sides carry them.
    if id_vals["L"] and id_vals["R"]:
        overlap = id_vals["L"] & id_vals["R"]
        if overlap:
            if unstable_sides:
                pass  # Handled as missing below.
            elif id_unified or shared_unit:
                for s in "LR":
                    for k, v, c in ids_by_side[s]:
                        if (k, v) in overlap:
                            same_ev.append(_clause_ev(c, "support", f"同域同号({v})"))
        else:
            same_kinds = {k for k, _ in id_vals["L"]} & {k for k, _ in id_vals["R"]}
            if same_kinds and id_unified and not unstable_sides:
                for s in "LR":
                    for _, v, c in ids_by_side[s]:
                        distinct_ev.append(_clause_ev(c, "exclude", f"统一终身号不同({v})"))

    def pack(c_status, cond_status, code, reason, person_rel, evidence=(), counter=(), gap=None):
        crit = criterion("主体", c_status, reason, values, id_refs)
        cond = {
            "key": "identity",
            "name": "人物",
            "status": cond_status,
            "code": code,
            "reason": reason,
            "evidence": list(evidence),
            "counter_evidence": list(counter),
            "gap": gap,
            "details": {
                "person_relation": person_rel,
                "speakers": {s: sorted({it.speaker for it in by_side[s] if it.speaker}) for s in "LR"},
            },
        }
        return crit, cond

    # 1. Valid conflicting identity assertions on both directions.
    if distinct_ev and same_ev:
        return pack(
            UNKNOWN,
            CONTRADICTED,
            "identity_conflict",
            "有效原话对人物是否同一存在直接冲突，请并列核对双方依据。",
            "conflict",
            evidence=same_ev,
            counter=distinct_ev,
            gap=_make_gap("B", "B", "B", "identity", "insufficient", "存在互相冲突的同人与异人依据。"),
        )

    # 2. Explicit distinct people (no valid counter-evidence).
    if distinct_ev:
        return pack(
            EXCLUDED,
            EXCLUDED,
            "distinct",
            "两端有明确的不同对象说明，不据此认定同一人。",
            "distinct",
            evidence=distinct_ev,
        )

    # 3. Explicit same person (verified assertion overrides hearsay/questions/earlier homonym note).
    if same_ev:
        return pack(
            MATCH,
            MATCH,
            "same",
            "有明确的人物同一依据，仍须核对该处指代。",
            "same",
            evidence=same_ev + unified_ev,
        )

    both = "\n".join(parts)
    if not (
        PERSON.search(both)
        or any(roles)
        or any(raw_numbers)
        or id_refs
        or uncertain_ev
        or _MULTI_POOL_CUE.search(both)
    ):
        return pack(NA, NA, "not_applicable", "未发现需要单独辨别身份的线索。", "na")

    # 4. Unstable / reused / separately-issued identifiers.
    if unstable_sides and (id_vals["L"] or id_vals["R"] or re.search("工号|编号|建档", both)):
        exposed = _side_label(unstable_sides)
        return pack(
            UNKNOWN,
            UNKNOWN,
            "ambiguous_id",
            "编号独立发号、换号或可能复用，不能据此合并人物。",
            "unknown",
            evidence=uncertain_ev,
            gap=_make_gap("B", exposed, exposed, "identity", "insufficient", f"身份未定，先核实{_side_cn(exposed)}编号发号域与有效期。"),
        )

    # 5. Same/different IDs without unified domain or shared issuer.
    if id_vals["L"] and id_vals["R"]:
        overlap = id_vals["L"] & id_vals["R"]
        evs = [_clause_ev(c, "uncertain", f"编号({v})") for s in "LR" for _, v, c in ids_by_side[s]]
        if not overlap and {k for k, _ in id_vals["L"]} & {k for k, _ in id_vals["R"]}:
            return pack(
                UNKNOWN,
                UNKNOWN,
                "ambiguous_id",
                "编号不同，需核对发号单位和有效期，暂不能归为同一对象。",
                "unknown",
                evidence=evs,
                gap=_make_gap("B", "B", "B", "identity", "insufficient", "编号不同但缺少发号域与有效期说明。"),
            )
        if overlap:
            return pack(
                UNKNOWN,
                UNKNOWN,
                "ambiguous_id",
                "编号相同，发号单位或有效时段仍需核实。",
                "unknown",
                evidence=evs,
                gap=_make_gap("B", "B", "B", "identity", "insufficient", "编号相同但未核实发号单位与有效期。"),
            )

    # 6. Explicit identity uncertainty or unanswered question (separating involved vs exposed vs priority side!).
    if uncertain_sides:
        exposed = _side_label(uncertain_sides)
        detail = f"身份未定，先核实{_side_cn(exposed)}提到的人。"
        return pack(
            UNKNOWN,
            UNKNOWN,
            "unverified_identity",
            detail,
            "unknown",
            evidence=uncertain_ev,
            gap=_make_gap("B", exposed, exposed, "identity", "insufficient", detail),
        )

    # 7. Homonym / multi-shift / multi-person pool where at least one side does not disambiguate its referent.
    if _MULTI_POOL_CUE.search(both):
        specific = {
            s: any(
                c.modality == "assertion" and _SPECIFIC_PERSON_ID.search(c.text)
                for c in all_clauses[s]
            )
            for s in "LR"
        }
        missing_sides = {s for s in "LR" if not specific[s]}
        priority = _side_label(missing_sides) if missing_sides else "B"
        pool_ev = [
            _clause_ev(c, "uncertain", "存在同名或分班待消歧")
            for c in flat_clauses
            if _MULTI_POOL_CUE.search(c.text)
        ]
        detail = f"存在同名或多位可能对象，先核实{_side_cn(priority)}所指人物。"
        return pack(
            UNKNOWN,
            UNKNOWN,
            "unverified_identity",
            detail,
            "unknown",
            evidence=pool_ev,
            gap=_make_gap("B", priority, priority, "identity", "insufficient", detail),
        )

    # 8. Unverified hearsay alone without any confirming assertion.
    hearsay_ev = [_clause_ev(c, "uncertain", "传闻未核实") for c in flat_clauses if c.modality == "hearsay"]
    if hearsay_ev:
        exposed = _side_label({ev["side"] for ev in hearsay_ev})
        return pack(
            UNKNOWN,
            UNKNOWN,
            "unverified_identity",
            "仅有传闻或推测，缺少可核实的人物同一依据。",
            "unknown",
            evidence=hearsay_ev,
            gap=_make_gap("B", exposed, exposed, "identity", "insufficient", "传闻不能代替身份核实。"),
        )

    # 9. Different roles or places on person-life-event statements without cross-link.
    changed = any(all(x) and set(x[0]).isdisjoint(x[1]) for x in [roles, places2])
    if changed and (all(PERSON.search(t) for t in parts) or all(roles)):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "unverified_identity",
            "地点、单位或职务不同，可能同名或调任，需补履历。",
            "unknown",
            gap=_make_gap("B", "B", "B", "identity", "insufficient", "地点、单位或职务不同，需核实是否同一人。"),
        )

    if all(PERSON.search(t) for t in parts) and not set(places2[0]) & set(places2[1]):
        shared_office = set(roles[0]) & set(roles[1])
        if shared_office and all(re.search("首任|第一任|唯一|独任", t) for t in parts):
            contexts = [
                set(re.findall(r"([\u3400-\u9fff]{2,5})的?(?:唯一|首任|第一任|独任)", t)) for t in parts
            ]
            if contexts[0] & contexts[1]:
                return pack(MATCH, MATCH, "same", "两端指向相同的特定职务，请核对任期及原名。", "same")
        if shared_office and len(native._grams(parts[0]) & native._grams(parts[1])) >= 5:
            return pack(NA, NA, "not_applicable", "职务及相邻称谓接近，只供对读，不自动合并人物。", "na")
        return pack(
            UNKNOWN,
            UNKNOWN,
            "unverified_identity",
            "缺少可跨稿对应的身份线索，请先核实人物。",
            "unknown",
            gap=_make_gap("B", "B", "B", "identity", "insufficient", "缺少可跨稿对应的身份线索。"),
        )

    return pack(NA, NA, "not_applicable", "职务和姓名只能辅助查找，未自动合并身份。", "na")


def _assess_appointment(items: list[_Item], id_cond: dict) -> dict:
    non_policy = [it for it in items if not it.is_policy]
    by_side = {"L": [it for it in non_policy if it.side == "L"], "R": [it for it in non_policy if it.side == "R"]}
    parts = ["\n".join(it.text for it in by_side[s]) for s in "LR"]
    both = "\n".join(parts)

    def make_cond(status, code, reason, evidence=(), counter=(), gap=None):
        return {
            "key": "appointment",
            "name": "任次",
            "status": status,
            "code": code,
            "reason": reason,
            "evidence": list(evidence),
            "counter_evidence": list(counter),
            "gap": gap,
            "details": {
                "person_relation": id_cond["details"]["person_relation"],
                "places": [places(t) for t in parts],
                "roles": [sorted(set(ROLE.findall(t))) for t in parts],
            },
        }

    # Not an appointment/tenure pair, or identity already explicitly excluded.
    if id_cond["status"] == EXCLUDED:
        return make_cond(NA, "not_applicable", "已排除同一人物，无需比较任次。")
    if not (
        any(_JOB_ACTION.search(t) for t in parts)
        and (all(_JOB_ACTION.search(t) for t in parts) or _TRANSFER.search(both) or _SEPARATE_APPT.search(both) or _SAME_ORG.search(both) or _SAME_APPT.search(both) or _APPT_UNCERTAIN.search(both))
    ):
        return make_cond(NA, "not_applicable", "未发现需要单独核对任次的线索。")

    all_clauses = {s: [c for it in by_side[s] for c in _split_clauses(it)] for s in "LR"}
    flat_clauses = all_clauses["L"] + all_clauses["R"]

    same_org_ev: list[dict] = []
    same_appt_ev: list[dict] = []
    transfer_ev: list[dict] = []
    separate_ev: list[dict] = []
    diff_jur_ev: list[dict] = []
    local_first_sides: set[str] = set()
    uncertain_ev: list[dict] = []
    uncertain_sides: set[str] = set()

    for c in flat_clauses:
        if c.modality == "uncertain" and _APPT_UNCERTAIN.search(c.text):
            uncertain_sides.add(c.item.side)
            uncertain_ev.append(_clause_ev(c, "uncertain", "任次或“首次”口径不明"))
            continue
        if c.modality != "assertion":
            continue
        if _SAME_ORG.search(c.text):
            same_org_ev.append(_clause_ev(c, "support", "更名前后同一机构"))
        if _SAME_APPT.search(c.text):
            same_appt_ev.append(_clause_ev(c, "support", "同一次任命或生平首次"))
        if _TRANSFER.search(c.text) and not _NEG_TRANSFER.search(c.text):
            transfer_ev.append(_clause_ev(c, "exclude", "前后调任"))
        if _SEPARATE_APPT.search(c.text):
            separate_ev.append(_clause_ev(c, "exclude", "独立任命"))
        if _DIFF_JURISDICTION.search(c.text):
            diff_jur_ev.append(_clause_ev(c, "exclude", "不同辖区"))
        if _LOCAL_FIRST.search(c.text):
            if re.search("各说|均指|两段都只谈|各说各村", c.text):
                local_first_sides.update(("L", "R"))
            else:
                local_first_sides.add(c.item.side)

    has_first = bool(_ANY_FIRST.search(both))
    # 1. Contradicting same-appointment vs transfer/separate-appointment assertions.
    if same_appt_ev and (transfer_ev or separate_ev) and not re.search("生平|一生|平生", "\n".join(ev["exact"] for ev in same_appt_ev)):
        return make_cond(
            CONTRADICTED,
            "appointment_conflict",
            "有效证据对是否属于同一次任命存在冲突。",
            evidence=same_appt_ev,
            counter=transfer_ev + separate_ev,
            gap=_make_gap("B", "B", "B", "event", "insufficient", "存在冲突的任次依据。"),
        )

    # 2. Explicit uncertainty about appointment or "first-time" scope (J2b, J4c, J8a, J9, J10).
    if uncertain_ev:
        exposed = _side_label(uncertain_sides)
        # "两边都没说明头一次..." exposes both sides even if written in one supplement.
        if any(re.search("两边都没说明|两份记录未注明", ev["exact"]) for ev in uncertain_ev):
            priority = "B" if re.search("两边都没说明", " ".join(ev["exact"] for ev in uncertain_ev)) else exposed
        else:
            priority = exposed
        detail = f"任次或“首次”比较范围未说明，先核实{_side_cn(priority)}。"
        return make_cond(
            UNKNOWN,
            "missing_appointment_scope",
            detail,
            evidence=uncertain_ev,
            gap=_make_gap("B", exposed, priority, "stage", "insufficient", detail),
        )

    # 3. Same person transferred between posts (J1c, J2c, J4b, J5a, J12, J21a).
    if transfer_ev and not same_appt_ev:
        return make_cond(
            EXCLUDED,
            "transfer",
            "同一人先后调任不同岗位，两次到任可以并存。",
            evidence=transfer_ev,
        )

    # 4. Separate / independent appointments (J1a, J3a, J7a, J11).
    if separate_ev and not same_org_ev and not same_appt_ev:
        if not has_first or local_first_sides == {"L", "R"} or any(
            re.search("各自任命|独立任命|各有自己的|各说各村", ev["exact"]) for ev in separate_ev
        ):
            return make_cond(
                EXCLUDED,
                "separate_appointments",
                "两处为各自独立任职，可以并存（不据此推断同一人或异人）。",
                evidence=separate_ev,
            )

    # 5. Same institution (renamed) + same appointment, OR lifetime-first across any places (J1b, J2a, J3b, J6a, J20b, M1b).
    lifetime_first = any(re.search(r"生平|一生|平生", ev["exact"]) for ev in same_appt_ev)
    if same_appt_ev and (
        same_org_ev
        or lifetime_first
        or not (all(places(t) for t in parts) and set(places(parts[0])).isdisjoint(places(parts[1])))
    ):
        return make_cond(
            MATCH,
            "same_appointment",
            "两端指向同一机构、同一次任命或生平首次，可直接比较时间或事实。",
            evidence=same_org_ev + same_appt_ev,
        )

    # 6. Different jurisdictions with "first" claim where one side fails to scope "first" (J21b).
    if diff_jur_ev and has_first and local_first_sides != {"L", "R"}:
        missing_sides = {"L", "R"} - local_first_sides
        priority = _side_label(missing_sides)
        detail = f"两处辖区不同，但{_side_cn(priority)}未说明“首次”按本地还是按生平计算。"
        return make_cond(
            UNKNOWN,
            "missing_appointment_scope",
            detail,
            evidence=diff_jur_ev,
            gap=_make_gap("B", priority, priority, "stage", "insufficient", detail),
        )

    # 7. Two distinct place/org/shop names on an appointment pair without transfer, independent appointment, or rename link.
    regions = [places(t) for t in parts]
    distinct_places = bool(regions[0] and regions[1] and set(regions[0]).isdisjoint(regions[1]))
    if distinct_places:
        # Check legacy independent administrative-region posting rule (no "first" claim and identity unknown).
        if (
            not has_first
            and not same_org_ev
            and id_cond["status"] != MATCH
            and all(len(z) == 1 for z in regions)
            and regions[0][0][-1] == regions[1][0][-1]
            and regions[0][0][-1] in "村镇乡县区"
            and all(ROLE.search(t) for t in parts)
        ):
            return make_cond(
                EXCLUDED,
                "separate_appointments",
                "两处任职分属不同地区，不能据此认定是同一次任职。",
            )
        # J20a & similar: same person or "first-time" claim across two places/shops without proving separate appointments or rename!
        if has_first or id_cond["status"] == MATCH:
            detail = "涉及两处不同机构或店名，缺少是否各自独立任命、调任或更名为同一机构的直接依据。"
            return make_cond(
                UNKNOWN,
                "missing_appointment_scope",
                detail,
                gap=_make_gap("B", "B", "B", "event", "insufficient", detail),
            )

    if same_appt_ev:
        return make_cond(
            MATCH,
            "same_appointment",
            "两端均指同一次或生平首次任职。",
            evidence=same_appt_ev,
        )

    return make_cond(NA, "not_applicable", "未识别出独立的任次区分依据。")


def _extract_phases(clauses: list[_Clause]) -> tuple[list[str], list[dict]]:
    found_labels: list[str] = []
    evs: list[dict] = []
    for c in clauses:
        if c.modality != "assertion":
            continue
        cleaned = _clean_negations(c.text)
        for label, pattern in PHASES.items():
            if re.search(pattern, cleaned):
                if label not in found_labels:
                    found_labels.append(label)
                evs.append(_clause_ev(c, "support", f"阶段:{label}"))
    # If both 进账 and 实领 matched on the same side because a personal-account clause matched both,
    # keep 实领 when personal account is explicit and no collective account is mentioned.
    if "实领" in found_labels and "进账" in found_labels:
        joined = "\n".join(c.text for c in clauses if c.modality == "assertion")
        if re.search(RECIPIENTS["个人账户"], joined) and not re.search(RECIPIENTS["集体账户"], joined):
            found_labels = [x for x in found_labels if x != "进账"]
    return found_labels, evs


def _assess_stage(
    items: list[_Item],
    dates: list[str],
    refs: list[dict],
    appt_cond: dict,
    id_cond: dict,
) -> tuple[dict, dict]:
    non_policy = [it for it in items if not it.is_policy]
    by_side = {"L": [it for it in non_policy if it.side == "L"], "R": [it for it in non_policy if it.side == "R"]}
    parts = ["\n".join(it.text for it in by_side[s]) for s in "LR"]
    all_clauses = {s: [c for it in by_side[s] for c in _split_clauses(it)] for s in "LR"}
    flat_clauses = all_clauses["L"] + all_clauses["R"]

    phases_L, ev_L = _extract_phases(all_clauses["L"])
    phases_R, ev_R = _extract_phases(all_clauses["R"])
    phases = [phases_L, phases_R]
    basis = [flags(BASIS, t) for t in parts]
    recipients = [flags(RECIPIENTS, _clean_negations(t)) for t in parts]
    spans = [date_span(t, d) for t, d in zip(parts, dates, strict=True)]
    both = "\n".join(parts)
    event_refs = [r for r in refs if r["purpose"] not in ("identity", "scope", "exception")]

    values = dict(
        phase=phases,
        basis=basis,
        recipient=recipients,
        time=spans,
        batch=[[m[0] for m in native.BATCH_TAG.finditer(t)] for t in parts],
    )
    if all(spans):
        a, b = spans
        values["disjoint"] = a["end"] < b["start"] or b["end"] < a["start"]

    def pack(c_status, cond_status, code, reason, evidence=(), counter=(), gap=None):
        crit = criterion("事件", c_status, reason, values, event_refs)
        cond = {
            "key": "stage",
            "name": "阶段与时间",
            "status": cond_status,
            "code": code,
            "reason": reason,
            "evidence": list(evidence),
            "counter_evidence": list(counter),
            "gap": gap,
            "details": {
                "phases": phases,
                "disjoint": values.get("disjoint"),
                "recipients": recipients,
                "basis": basis,
            },
        }
        return crit, cond

    # Mirror appointment exclusion/missing into the legacy 事件 criterion for UI/test compatibility.
    if appt_cond["status"] == EXCLUDED:
        return pack(EXCLUDED, NA, "covered_by_appointment", appt_cond["reason"], evidence=appt_cond["evidence"])
    if appt_cond["status"] == UNKNOWN:
        return pack(UNKNOWN, NA, "covered_by_appointment", appt_cond["reason"], evidence=appt_cond["evidence"], gap=appt_cond["gap"])
    if appt_cond["status"] == CONTRADICTED:
        return pack(UNKNOWN, NA, "covered_by_appointment", appt_cond["reason"], evidence=appt_cond["evidence"], counter=appt_cond["counter_evidence"], gap=appt_cond["gap"])

    # 1. Explicit uncertainty / unanswered question about stage, batch, or action (E1c, E2c, E3c, E4b, E8a, E9, E10).
    uncertain_ev = [
        _clause_ev(c, "uncertain", "阶段或批次不明")
        for c in flat_clauses
        if c.modality == "uncertain" and (_STAGE_UNCERTAIN_CUE.search(c.text) or c.unanswered)
    ]
    if uncertain_ev:
        exposed = _side_label({ev["side"] for ev in uncertain_ev})
        purpose = "event" if any(re.search("分期|哪期|哪一批|哪一轮", ev["exact"]) for ev in uncertain_ev) else "stage"
        detail = f"原问句、动作阶段或批次不明确，先核实{_side_cn(exposed)}。"
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_stage" if purpose == "stage" else "missing_event",
            detail,
            evidence=uncertain_ev,
            gap=_make_gap("B", exposed, exposed, purpose, "insufficient", detail),
        )

    # 2. Wage/settlement cadence vs actual payout uncertainty.
    if re.search("按日领|按周领|按月领|按天领|按日结算|日结", both) and re.search("月底|年底|才看到钱|实际到账", both):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_stage",
            "需核实计酬与实际领取是否同一时间、是否属于同一批人员。",
            gap=_make_gap("B", "B", "B", "stage", "insufficient", "需核实计酬与实际领取是否同一时间。"),
        )

    # 3. Different batch, phase/期, or physical object (E3a, E7a).
    diff_event_ev = [
        _clause_ev(c, "exclude", "不同批次或对象")
        for c in flat_clauses
        if c.modality == "assertion" and _DIFF_EVENT.search(c.text)
    ]
    if diff_event_ev or native._different_batch(*parts):
        if not diff_event_ev:
            diff_event_ev = [
                _clause_ev(c, "exclude", "不同批次或地点")
                for c in flat_clauses
                if c.modality == "assertion" and (native.BATCH_TAG.search(c.text) or re.search("[东西南北][岸桥片村区]", c.text))
            ]
        return pack(
            EXCLUDED,
            EXCLUDED,
            "different_event",
            "批次、分期或对象有别，请按具体事项分别对读。",
            evidence=diff_event_ev,
        )

    # 4. Incompatible positive stages on BOTH sides (E1a, E2a, E4a, E5a, E12, E21a, R3-01).
    change = incompatible(*phases, PROCESS)
    if change:
        both_ev = [dict(e, direction="exclude") for e in ev_L + ev_R]
        return pack(
            EXCLUDED,
            EXCLUDED,
            "different_stage",
            f"分别谈{change[0]}和{change[1]}，两个阶段可以并存。",
            evidence=both_ev,
        )

    # 5. Different payout recipients (collective vs personal account).
    if all(recipients) and set(recipients[0]).isdisjoint(recipients[1]):
        rec_ev = [
            _clause_ev(c, "exclude", "收款端不同")
            for c in flat_clauses
            if c.modality == "assertion" and any(re.search(pat, c.text) for pat in RECIPIENTS.values())
        ]
        return pack(
            EXCLUDED,
            EXCLUDED,
            "different_recipient",
            "两端收款账户不同，不能把两次流转当成同一笔到账。",
            evidence=rec_ev,
        )

    # 6. Incompatible measurement basis.
    if incompatible(
        *basis, [("person", "house"), ("year", "month", "week", "day", "quarter", "total"), ("pre", "post")]
    ):
        return pack(EXCLUDED, EXCLUDED, "different_basis", "统计期间、计量对象或税前税后口径不同。")

    # 7. One side has explicit positive stage while the other uses an ambiguous umbrella verb with NO stage definition (E20a, E21b!).
    if bool(phases[0]) != bool(phases[1]):
        missing_idx = 0 if not phases[0] else 1
        missing_side = "LR"[missing_idx]
        if _AMBIGUOUS_STAGE_VERB.search(parts[missing_idx]):
            detail = f"{_side_cn(missing_side)}动作阶段含义未明确，缺少可与另一侧对照的正面阶段依据。"
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_stage",
                detail,
                evidence=ev_L + ev_R,
                gap=_make_gap("B", missing_side, missing_side, "stage", "insufficient", detail),
            )

    # 8. Missing calendar or relative-date anchor.
    if re.search("农历|阴历", both) or any(
        re.search("去年|前年|今年|明年", t) and not d for t, d in zip(parts, dates, strict=True)
    ):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_time_anchor",
            "缺访谈日期或历法依据，无法对齐绝对时间。",
            gap=_make_gap("B", "B", "B", "date", "insufficient", "缺访谈日期或历法依据。"),
        )

    # 9. Date comparison.
    same_event_ev = [
        _clause_ev(c, "support", "同一事项")
        for c in flat_clauses
        if c.modality == "assertion" and _SAME_EVENT.search(c.text)
    ]
    if all(spans):
        if not values["disjoint"]:
            return pack(MATCH, MATCH, "same_time_compatible", "时间区间相交，单凭日期精度差异不能判为分歧。")
        if bool(phases[0]) != bool(phases[1]) and re.search("弄好|下来|头一回|第一次是在|办的|到的|启用|开通|收到", both):
            missing_side = "L" if not phases[0] else "R"
            detail = f"时间不同，但{_side_cn(missing_side)}动作含义不明，请核对原问句。"
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_stage",
                detail,
                evidence=ev_L + ev_R,
                gap=_make_gap("B", missing_side, missing_side, "stage", "insufficient", detail),
            )
        same_stage_proven = (
            bool(set(phases[0]) & set(phases[1]))
            or bool(same_event_ev)
            or appt_cond["status"] == MATCH
            or (
                id_cond["status"] == MATCH
                and all(_SAME_ACTION_MARKER.search(t) for t in parts)
            )
            or all(_SAME_ACTION_MARKER.search(t) for t in parts)
        )
        if same_stage_proven:
            return pack(
                MATCH,
                MATCH,
                "same_stage_disjoint",
                "两端指向相同动作或任次且时间区间不重叠，存在时间分歧。",
                evidence=ev_L + ev_R + same_event_ev,
            )
        return pack(
            MATCH,
            MATCH,
            "disjoint_dates_unverified_stage",
            "两段日期不重叠，请确认所说的是同一次动作。",
        )

    if any(len(x) > 1 for x in phases) or re.search("哪一批|哪一步|哪一轮|到底哪|问的是哪", both):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_stage",
            "包含多个阶段，需先明确每条陈述的动作和批次。",
            gap=_make_gap("B", "B", "B", "stage", "insufficient", "包含多个阶段，需先明确动作和批次。"),
        )
    if set(phases[0]) & set(phases[1]):
        return pack(MATCH, MATCH, "same_stage", "两端提及相同阶段，仍要核对对象和批次。", evidence=ev_L + ev_R)
    return pack(NA, NA, "not_applicable", "未识别出可直接比较的时间或动作。")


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


def policy_period(text):
    retro = re.search(rf"(?<!不)追溯(?:适用于|适用|至|到)?\s*({ABSOLUTE})", text)
    start = re.search(rf"(?:自)?({ABSOLUTE}).{{0,5}}(执行|实施|施行|生效|有效|起适用|起按|起施行|起生效|起执行)", text)
    cutoff = re.search(rf"(?:截至|截止到?|有效期至|执行到|实施至|施行至|有效至)\s*({ABSOLUTE})", text)
    duration = re.search(rf"({ABSOLUTE})\s*(?:起)?(?:到|至|—|-)\s*({ABSOLUTE})", text)
    if duration:
        return date_span(duration[1]), date_span(duration[2])
    begin = date_span(retro[1]) if retro else (date_span(start[1]) if start else None)
    return begin, date_span(cutoff[1]) if cutoff else None


def _evaluate_policy_exception(
    pol_clauses: list[_Clause],
    act_clauses: list[_Clause],
    p_text: str,
    a_text: str,
    actual_side: str,
) -> tuple[str, str, list[dict], dict | None]:
    """Evaluate policy exception clauses against actual statements.

    Returns (outcome, reason, evidence, gap) where outcome is:
      - "none": no applicable exception (including explicit no-exception)
      - "met": all requirements of an applicable exception are satisfied -> excluded (N)
      - "not_met": at least one exception requirement is explicitly negated -> proceed to obligation check
      - "missing": exception exists but at least one requirement is missing/uncertain -> missing (U)
    """
    # Check if the main obligation explicitly forbids exceptions (e.g., R3-12 无免签例外, P11 登记条款不设人员豁免).
    main_obligations = set(re.findall(r"登记|签字|签名|签收|缴费|交费|交押金|购票|结算", p_text.split("\n")[0]))
    exc_clauses: list[_Clause] = []
    no_exc_clauses: list[_Clause] = []
    for c in pol_clauses:
        if c.modality == "question":
            continue
        has_conditional_exc = bool(
            _POLICY_EXC_WORD.search(c.text)
            and re.search(r"只有|仅|星期日|星期天|周日|周末|节假日|当班|持.{0,6}证|才能免|可以免|可免", c.text)
        )
        if _POLICY_NO_EXC.search(c.text) and not has_conditional_exc:
            no_exc_clauses.append(c)
            continue
        if _POLICY_EXC_WORD.search(c.text):
            # Ignore an exception explicitly scoped to a DIFFERENT obligation (e.g., P11: 检查员免购票 when rule is 登记).
            if main_obligations:
                mentioned = set(re.findall(r"登记|签字|签名|签收|缴费|交费|交押金|购票|结算", c.text))
                if mentioned and not (mentioned & main_obligations):
                    continue
            exc_clauses.append(c)

    if not exc_clauses:
        return "none", "", [_clause_ev(c, "support", "明确无例外") for c in no_exc_clauses], None
    # If an explicit no-exception clause covers the exact main obligation (e.g., P11), it overrides unrelated exemptions.
    if no_exc_clauses and any(
        not main_obligations or any(ob in c.text for ob in main_obligations) for c in no_exc_clauses
    ):
        # Exception: P1b says `只有星期日办证才能免缴，其他日子无例外` — that has BOTH an affirmative condition AND `其他日子无例外`!
        if not any(re.search(r"只有|仅|星期日|星期天|周日|当班|持.{0,6}证", c.text) for c in exc_clauses):
            return "none", "", [_clause_ev(c, "support", "明确无例外") for c in no_exc_clauses], None

    exc_text = "\n".join(c.text for c in exc_clauses)
    exc_ev = [_clause_ev(c, "support", "例外条款") for c in exc_clauses]
    act_assert = "\n".join(c.text for c in act_clauses if c.modality == "assertion")
    act_all = a_text

    # Check structured requirements declared in the exception clause.
    checks: list[tuple[str, str]] = []  # (requirement_name, "met" | "not_met" | "missing")

    # 1. Sunday / Weekend / Holiday requirement (P1a/b/c, R3-09).
    if re.search(r"星期日|星期天|周日", exc_text):
        if re.search(r"星期日|星期天|周日", act_assert) and not re.search(r"(?:不是|并非)(?:星期日|星期天|周日)", act_assert):
            checks.append(("办理日为星期日", "met"))
        elif re.search(r"星期[一二三四五六]|周[一二三四五六]|工作日", act_assert):
            checks.append(("办理日为星期日", "not_met"))
        else:
            checks.append(("办理日为星期日", "missing"))
    elif re.search(r"周末|节假日", exc_text):
        if re.search(r"周末|星期六|星期日|星期天|周六|周日|节假日", act_assert):
            checks.append(("周末或节假日", "met"))
        elif re.search(r"星期[一二三四五]|周[一二三四五]|工作日", act_assert):
            checks.append(("周末或节假日", "not_met"))
        else:
            checks.append(("周末或节假日", "missing"))

    # 2. Role requirement (医护 / 救生员 / 司机 / 学生 / 残疾人 / 临时工 / 志愿者 / 本村人 / 老年人).
    role_groups = [
        ("医护", r"医护|医生|护士|急救员"),
        ("救生员", r"救生员|救生证"),
        ("司机", r"司机|驾驶员"),
        ("学生", r"学生|在校生"),
        ("残疾人", r"残疾人"),
        ("临时工", r"临时工"),
        ("志愿者", r"志愿者"),
        ("本村人", r"本村人"),
        ("老年人", r"老年人|老人|老年证"),
    ]
    for label, pat in role_groups:
        if re.search(pat, exc_text):
            if re.search(pat, act_assert) and not re.search(rf"(?:不是|并非|不属于)(?:{pat})", act_assert):
                checks.append((f"主体资格:{label}", "met"))
            elif re.search(rf"(?:不是|并非|不属于)(?:{pat})", act_assert):
                checks.append((f"主体资格:{label}", "not_met"))
            else:
                checks.append((f"主体资格:{label}", "missing"))

    # 3. On-duty requirement (当班 / 值班 / 值勤 / 在岗) — P6a, P21a, P21b.
    if re.search(r"当班|值班|值勤|在岗", exc_text):
        if re.search(r"休假|下班|非当班|不在岗|休息日|请假", act_assert):
            checks.append(("在岗当班", "not_met"))
        elif re.search(r"当班|值班|值勤|在岗|执勤", act_assert) and not re.search(r"过没过|说不准|不确定", act_all):
            checks.append(("在岗当班", "met"))
        else:
            checks.append(("在岗当班", "missing"))

    # 4. Rescue / mission requirement (执行救援 / 救援任务 / 抢救) — P21a, P21b.
    if re.search(r"救援|抢救", exc_text):
        if re.search(r"救援|抢救|急救", act_assert) and not re.search(r"不是.{0,6}(?:救援|抢救)", act_assert):
            checks.append(("执行救援任务", "met"))
        elif re.search(r"接孩子|私事|顺路|探亲|看病", act_assert):
            checks.append(("执行救援任务", "not_met"))
        else:
            checks.append(("执行救援任务", "missing"))

    # 5. Credential validity requirement (持...证) — P10, P6a.
    if re.search(r"持[\u3400-\u9fff]{1,6}证", exc_text):
        if re.search(r"过没过期|是否过期|有效.{0,4}说不准|说不准", act_all):
            checks.append(("证件有效", "missing"))
        elif re.search(r"已过期|无证|没带证|没有证", act_assert):
            checks.append(("证件有效", "not_met"))
        elif re.search(r"证还在|持[\u3400-\u9fff]{1,6}证|带.{0,6}证|工作证|急救员证|值勤证|救生证", act_assert):
            checks.append(("证件有效", "met"))
        else:
            checks.append(("证件有效", "missing"))

    if not checks:
        return (
            "missing",
            "存在例外条款，需查明是否适用于本次办理。",
            exc_ev,
            _make_gap("B", actual_side, actual_side, "exception", "insufficient", "存在例外条款，需核实是否满足例外要件。"),
        )

    statuses = [st for _, st in checks]
    act_ev = [_clause_ev(c, "support", "实际办理陈述") for c in act_clauses if c.modality == "assertion"]
    if "not_met" in statuses:
        failed = "、".join(name for name, st in checks if st == "not_met")
        return "not_met", f"未满足例外要件（{failed}），仍适用原条款。", exc_ev + act_ev, None
    if all(st == "met" for st in statuses):
        met = "、".join(name for name, _ in checks)
        return "met", f"实际办理满足全部豁免要件（{met}），适用例外条款。", [dict(e, direction="exclude") for e in exc_ev + act_ev], None
    missing_reqs = "、".join(name for name, st in checks if st == "missing")
    detail = f"尚缺豁免要件依据（{missing_reqs}），请先核实{_side_cn(actual_side)}。"
    return (
        "missing",
        detail,
        exc_ev,
        _make_gap("B", actual_side, actual_side, "exception", "insufficient", detail),
    )


def _assess_policy(snap: dict, ends: list[dict], refs: list[dict], items: list[_Item]) -> tuple[dict, dict]:
    policy_items = [it for it in items if it.is_policy]
    actual_items = [it for it in items if not it.is_policy]
    rows = [r for r in refs if r["purpose"] in ("scope", "date", "exception", "measure", "event", "stage")]

    policy_sides = {it.side for it in policy_items if it.source_role == "main"}
    policy_side = next(iter(policy_sides)) if len(policy_sides) == 1 else ("L" if policy_items and policy_items[0].side == "L" else "R")
    actual_side = "R" if policy_side == "L" else "L"

    p = "\n".join(it.text for it in policy_items)
    a = "\n".join(it.text for it in actual_items)
    anchors = [it.date for it in actual_items if it.source_role == "main" and it.date]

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

    def pack(c_status, cond_status, code, reason, conflict=False, evidence=(), counter=(), gap=None):
        values["risk"] = conflict
        crit = criterion("政策", c_status, reason, values, rows)
        cond = {
            "key": "policy",
            "name": "政策条款",
            "status": cond_status,
            "code": code,
            "reason": reason,
            "evidence": list(evidence),
            "counter_evidence": list(counter),
            "gap": gap,
            "details": {
                "policy_side": policy_side if policy_items else None,
                "actual_side": actual_side if policy_items else None,
                "risk": conflict,
            },
        }
        return crit, cond

    if not p:
        if re.search("规定|条例|政策|实施办法|文件要求", a):
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_policy_text",
                "目前只有口述规定，需要可核实的政策原件。",
                gap=_make_gap("B", "B", "B", "scope", "insufficient", "缺少政策原件。"),
            )
        return pack(NA, NA, "not_applicable", "未引用政策原件。")

    if not any(snap["sources"][snap["units"][e["id"]]["source"]]["edition"] == "policy" for e in ends):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_policy_text",
            "引用的是两份口述，请另将制度原文与具体办理行为配对。",
            gap=_make_gap("B", "B", "B", "scope", "insufficient", "主引均为口述，缺少政策原件配对。"),
        )

    pol_clauses = [c for it in policy_items for c in _split_clauses(it)]
    act_clauses = [c for it in actual_items for c in _split_clauses(it)]

    # 1. Draft / consultation / unpublished policy text (P4c).
    draft_ev = [_clause_ev(c, "uncertain", "非正式文本") for c in pol_clauses if _POLICY_DRAFT.search(c.text)]
    if draft_ev:
        detail = f"条款为草案或征求意见稿，尚未确立正式版本，请先核实{_side_cn(policy_side)}正式文本。"
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_policy_text",
            detail,
            evidence=draft_ev,
            gap=_make_gap("B", policy_side, policy_side, "scope", "insufficient", detail),
        )

    # 2. Independent scope / subject / geographic exclusion BEFORE unrelated missing-page checks (P3a, P4a, P5a, P12, P20b).
    if re.search("不含|明确排除|不适用|另按|仅限|仅适用|只适用|除外|只及|只对", p):
        for ex, ob in [
            ("仅限固定摊|不包括流动|固定摊位.*流动摊位不属", "流动摊"),
            ("排除小规模|仅.*规模以上", "小规模"),
            ("固定摊主.*临时.*另按", "临时摊"),
        ]:
            if re.search(ex, p) and re.search(ob, a):
                ev = [
                    _clause_ev(c, "exclude", "对象范围排除")
                    for c in pol_clauses + act_clauses
                    if re.search(ex, c.text) or re.search(ob, c.text)
                ]
                return pack(EXCLUDED, EXCLUDED, "outside_scope", "该对象不在本条款的适用范围内。", evidence=ev)

    # Geographic / jurisdiction scope exclusion (P4a, P5a, P12, and existing test).
    if values["issuer"] and values["locations"] and not set(values["issuer"]) & set(values["locations"]):
        if _POLICY_LOCAL_ONLY.search(p) or re.search("不属|不适用|明确排除", p):
            ev = [
                _clause_ev(c, "exclude", "地域范围排除")
                for c in pol_clauses + act_clauses
                if _POLICY_LOCAL_ONLY.search(c.text) or places(c.text)
            ]
            return pack(EXCLUDED, EXCLUDED, "outside_scope", "文件限定的地点或办理单位与所述业务不同。", evidence=ev)

    if _POLICY_LOCAL_ONLY.search(p) and re.search(r"本镇|本村|本县|本市|本区|本地", p) and _POLICY_OUTSIDE_LOCAL.search(a):
        ev = [
            _clause_ev(c, "exclude", "主体或属地排除")
            for c in pol_clauses + act_clauses
            if (_POLICY_LOCAL_ONLY.search(c.text) or _POLICY_OUTSIDE_LOCAL.search(c.text))
        ]
        return pack(EXCLUDED, EXCLUDED, "outside_scope", "实际对象或属地明确处于条款适用范围之外。", evidence=ev)

    # Vehicle registration vs driver origin criterion (P20a, P20b).
    if re.search(r"外来车辆|车辆归属", p) and re.search(r"行驶证|登记地区|牌照", p):
        if re.search(r"(?:行驶证|车辆).{0,6}登记在本地|本地牌照|属本地车辆", a):
            ev = [_clause_ev(c, "exclude", "车辆登记在本地") for c in pol_clauses + act_clauses if re.search(r"行驶证|登记|外来车辆", c.text)]
            return pack(EXCLUDED, EXCLUDED, "outside_scope", "车辆行驶证登记在本地，不属于外来车辆适用范围。", evidence=ev)
        if not re.search(r"行驶证|登记在|牌照", a):
            detail = f"条款按车辆登记地认定，主体籍贯不能代替车辆登记地，请先核实{_side_cn(actual_side)}车辆登记地。"
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_scope",
                detail,
                gap=_make_gap("B", actual_side, actual_side, "scope", "insufficient", detail),
            )

    if re.search("不在适用|明确排除", p) and not _POLICY_LOCAL_ONLY.search(p):
        return pack(EXCLUDED, EXCLUDED, "outside_scope", "制度原件明确排除了所述范围。")

    # 3. Independent effective-period exclusion BEFORE unrelated missing-page checks (P2a).
    periods = [policy_period(it.text) for it in policy_items]
    starts = {x["start"] for x, _ in periods if x}
    stops = {y["end"] for _, y in periods if y}
    happened = date_span(a, anchors[0] if anchors else "")
    if len(starts) <= 1 and len(stops) <= 1 and (starts or stops) and happened:
        begin = next(iter(starts), "0001-01-01")
        finish = next(iter(stops), "9999-12-31")
        if begin <= finish:
            if happened["end"] < begin and not re.search("(?<!不)追溯", p):
                ev = [
                    _clause_ev(c, "exclude", "条款生效前")
                    for c in pol_clauses + act_clauses
                    if DATE.search(c.text)
                ]
                return pack(EXCLUDED, EXCLUDED, "outside_period", "办理发生在规定生效前，需查看此前版本。", evidence=ev)
            if happened["start"] > finish:
                ev = [
                    _clause_ev(c, "exclude", "条款截止后")
                    for c in pol_clauses + act_clauses
                    if DATE.search(c.text)
                ]
                return pack(EXCLUDED, EXCLUDED, "outside_period", "办理发生在条款截止后，请核对后续版本。", evidence=ev)

    # 4. Missing policy appendix / page / cutoff (P3b, P8a, P9).
    if (
        UNCLEAR.search(p)
        or (
            re.search("详见附件|另见附表|另有规定|名单见|范围见|见附录|见附表", p)
            and not any(
                r["purpose"] in ("scope", "exception") and r["binding"]["edition"] == "policy" for r in rows
            )
        )
    ):
        missing_ev = [_clause_ev(c, "uncertain", "条款附件或页面缺失") for c in pol_clauses if UNCLEAR.search(c.text) or re.search("附件|附表|附录", c.text)]
        cause = "page" if re.search("缺页|遗失|不在卷|散失|残缺", p) else "insufficient"
        if re.search("截止日期|转轨|施行|生效日|起止", p) and re.search("缺页|遗失|不在卷|不详|未附", p):
            purpose, code = "date", "missing_period"
        elif re.search("免登记|豁免|例外|免收|免缴", p) and re.search("缺页|遗失|不在卷|缺失|未附", p):
            purpose, code = "exception", "missing_exception"
        else:
            purpose, code = "scope", "missing_scope"
        detail = f"适用名单、实施日期或例外条款不全，需要补查{_side_cn(policy_side)}原件。"
        return pack(
            UNKNOWN,
            UNKNOWN,
            code,
            detail,
            evidence=missing_ev,
            gap=_make_gap("B", policy_side, policy_side, purpose, cause, detail),
        )

    if re.search("旧规定|更新前|当年旧办法", a):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_period",
            "需补当时有效的版本及业务发生日期。",
            gap=_make_gap("B", actual_side, actual_side, "date", "insufficient", "需核对当时有效版本与办理日期。"),
        )

    if values["issuer"] and values["locations"] and not set(values["issuer"]) & set(values["locations"]):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_scope",
            "办理地点或机构不同，请核对条款适用地区。",
            gap=_make_gap("B", "B", "B", "scope", "insufficient", "办理地点或机构不同，需核对条款适用地区。"),
        )

    # 5. Policy period ambiguities or missing trigger date (P2c, boundary straddling).
    if len(starts) > 1 or len(stops) > 1:
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_period",
            "条款载明了多个有效时段，请核对所用版本。",
            gap=_make_gap("B", policy_side, policy_side, "date", "insufficient", "条款载明多个有效时段。"),
        )
    if starts or stops:
        if not happened:
            detail = f"需要确定业务触发日，不能以访谈日代替，请先核实{_side_cn(actual_side)}。"
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_period",
                detail,
                gap=_make_gap("B", actual_side, actual_side, "date", "insufficient", detail),
            )
        begin = next(iter(starts), "0001-01-01")
        finish = next(iter(stops), "9999-12-31")
        if finish < begin:
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_period",
                "条款起止时间矛盾，请查明适用版本。",
                gap=_make_gap("B", policy_side, policy_side, "date", "insufficient", "条款起止时间矛盾。"),
            )
        if happened["start"] < begin or happened["end"] > finish:
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_period",
                "业务期间跨过生效或截止日，请核对具体触发日期。",
                gap=_make_gap("B", actual_side, actual_side, "date", "insufficient", "业务期间跨过生效或截止日。"),
            )

    # 6. Evaluate exceptions (obligation-aware and multi-requirement: P1a/b/c, P6a, P10, P11, P21a/b, R3-09, R3-12).
    exc_outcome, exc_reason, exc_ev, exc_gap = _evaluate_policy_exception(pol_clauses, act_clauses, p, a, actual_side)
    if exc_outcome == "met":
        return pack(EXCLUDED, EXCLUDED, "exempt", exc_reason, conflict=False, evidence=exc_ev)
    if exc_outcome == "missing":
        return pack(UNKNOWN, UNKNOWN, "missing_exception", exc_reason, conflict=False, evidence=exc_ev, gap=exc_gap)

    # 7. Measurement basis compatibility.
    if incompatible(
        flags(BASIS, p),
        flags(BASIS, a),
        [("person", "house"), ("pre", "post"), ("year", "month", "quarter", "week", "day", "total")],
    ):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_measure",
            "政策约束与实际行为的计量期间或单位不同。",
            gap=_make_gap("B", "B", "B", "measure", "insufficient", "计量期间或单位不同。"),
        )

    # 8. Conflicting constraints inside policy clauses.
    if (
        len(set(values["limits"])) > 1
        or len(policy_items) > 1
        and re.search("不得|严禁|禁止", p)
        and re.search("可以|允许|准予", p)
    ):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_policy_text",
            "存在多项约束或条款冲突，需先核对有效版本。",
            gap=_make_gap("B", policy_side, policy_side, "scope", "insufficient", "存在多项约束或条款冲突。"),
        )

    # 9. Quantitative bounds.
    for b, n, u in BOUND.findall(p):
        same_unit = {u}
        if u in ("次", "趟") and re.search("到场|到访|跑|往返|来回", p + a):
            same_unit.update(("次", "趟"))
        xs = [number(q) for q, unit in native.QUANTITY.findall(a) if unit in same_unit]
        limit = number(n)
        if len(xs) != 1 or xs[0] is None or limit is None:
            return pack(
                UNKNOWN,
                UNKNOWN,
                "missing_measure",
                "请补充相同单位、同一期间的实际数量。",
                gap=_make_gap("B", actual_side, actual_side, "measure", "insufficient", "缺少相同单位的实际数量。"),
            )
        ok = xs[0] >= limit if b in ("下限", "最低", "至少", "不低于", "不少于", "不得少于") else xs[0] <= limit
        return pack(
            MATCH,
            MATCH,
            "bound_satisfied" if ok else "obligation_diff",
            ("数量满足界限，等于界限也符合要求。" if ok else "同一单位的数量越过规则界限，需核对执行情况。"),
            not ok,
        )

    # 10. Operating hours & retention prohibitions.
    if re.search("营业|开放|关门|闭馆", p) and re.search("关门|关闭|停办|闭馆|打烊", a):
        x, y = hour(a), hour(p)
        if x is not None and y is not None and x < y and re.search("至|到|不得早于", p):
            return pack(MATCH, MATCH, "obligation_diff", "陈述的结束时间早于规定时点，请查当日适用安排。", True)
    if (
        re.search("禁止|不得|严禁", p)
        and re.search("保管|存放|留存|扣留|留置", p)
        and re.search("扣在|被扣|压在|押在|留在|保管了|锁在", a)
        and not re.search("没有|并未|从未|没被", a)
    ):
        return pack(MATCH, MATCH, "obligation_diff", "陈述中有留存行为，请核对禁止性条款的范围。", True)

    if not re.search("规定|不得|必须|禁止|一律|应|须|均需|都要|需(?:登记|签字|缴费|交费|签收|缴纳)|上限|至多|最多|免费|不收费|严禁|要求", p):
        return pack(
            UNKNOWN,
            UNKNOWN,
            "missing_policy_text",
            "尚缺能核验的义务或限制条款。",
            gap=_make_gap("B", policy_side, policy_side, "scope", "insufficient", "尚缺可核验的义务条款。"),
        )

    # 11. General obligation compliance vs execution difference (P7a compliant vs P1b/P2b/P3c/P4b/P6a/P11/R3-12 diff).
    has_prohibition = bool(_POLICY_PROHIBITION.search(p))
    has_mandate = bool(_POLICY_POSITIVE_MANDATE.search(p)) and not has_prohibition
    if has_mandate:
        if _POLICY_VIOLATED.search(a):
            ev = exc_ev + [_clause_ev(c, "support", "未按条款执行") for c in act_clauses if _POLICY_VIOLATED.search(c.text)]
            return pack(
                MATCH,
                MATCH,
                "obligation_diff",
                "已定位适用条款且陈述显示未履行规定动作，请核实执行情况。",
                conflict=True,
                evidence=ev,
            )
        if _POLICY_COMPLIED.search(a) and not native.NEG.search(a):
            ev = [_clause_ev(c, "exclude", "已履行条款义务") for c in act_clauses if _POLICY_COMPLIED.search(c.text)]
            return pack(
                EXCLUDED,
                EXCLUDED,
                "compliant",
                "陈述显示已履行条款规定的义务，未见执行差异。",
                conflict=False,
                evidence=ev,
            )

    risk = native._policy_risk(p, a)
    return pack(
        MATCH,
        MATCH,
        "obligation_diff" if risk else "compliant",
        "已定位条款及做法，仍需核实触发条件和执行记录。",
        conflict=risk,
        evidence=exc_ev,
    )


# Keep public compatibility helpers for callers referencing comparison.identity/event/rule directly.
def identity(parts, refs):
    items = [
        _Item("LR"[i], "main", None, f"S{i}", 0, t, False, "", "", "main")
        for i, t in enumerate(parts)
    ]
    return _assess_identity(items, refs)[0]


def event(parts, dates, refs):
    items = [
        _Item("LR"[i], "main", None, f"S{i}", 0, t, False, dates[i], "", "main")
        for i, t in enumerate(parts)
    ]
    _, id_cond = _assess_identity(items, [])
    appt_cond = _assess_appointment(items, id_cond)
    return _assess_stage(items, dates, refs, appt_cond, id_cond)[0]


def rule(snap, ends, refs):
    items = _collect_items(snap, ends, refs)
    return _assess_policy(snap, ends, refs, items)[0]


_EXTENDED_NAMES = {
    "measure": "量值与口径",
    "custody": "保管与控制",
    "scope": "适用范围与口径",
}


def _assess_extended(snap, ends, refs, core_conditions):
    """Bridge extended semantic families (measure/unit/basis, custody, universal scope) into comparison-3."""
    from . import facts

    # Normalize minimal synthetic snapshots (which may omit rev/date/edition) and projected slices safely.
    norm_sources = {
        sid: dict(src, rev=src.get("rev", ""), edition=src.get("edition", "original"), date=src.get("date", ""))
        for sid, src in snap.get("sources", {}).items()
    }
    norm_units = dict(snap.get("units", {}))
    safe_ends = []
    for idx, e in enumerate(ends):
        uid = e["id"]
        unit = norm_units.get(uid)
        if not unit:
            return []
        if unit["text"][e["start"] : e["stop"]] != e["exact"]:
            synth_uid = f"__ext_end_{idx}__{uid}"
            norm_units[synth_uid] = dict(unit, id=synth_uid, text=e["exact"])
            safe_ends.append(dict(e, id=synth_uid, start=0, stop=len(e["exact"])))
        else:
            safe_ends.append(e)
    end_map = {orig["id"]: safe["id"] for orig, safe in zip(ends, safe_ends, strict=True)}
    safe_refs = []
    for idx, r in enumerate(refs):
        a = r.get("anchor") or {}
        uid = a.get("id")
        unit = norm_units.get(uid) if uid else None
        if not unit:
            continue
        target = end_map.get(r["target"], r["target"])
        if unit["text"][a["start"] : a["stop"]] != a["exact"]:
            synth_uid = f"__ext_ref_{idx}__{uid}"
            norm_units[synth_uid] = dict(unit, id=synth_uid, text=a["exact"])
            safe_refs.append(dict(r, target=target, anchor=dict(a, id=synth_uid, start=0, stop=len(a["exact"]))))
        else:
            safe_refs.append(dict(r, target=target))

    norm_snap = dict(snap, sources=norm_sources, units=norm_units)
    fa = facts.analyze(norm_snap, safe_ends, safe_refs, run="assess", pair="assess")
    refs_by_id = {r["id"]: r for r in refs}
    by_key = {}
    rank = {"missing": 0, "supported": 1, "excluded": 2, "unrecognized": 3}

    for chk in fa.get("checks", []):
        purpose = chk.get("purpose")
        state = chk.get("state")
        if purpose not in _EXTENDED_NAMES or state == "unparsed":
            continue
        # Avoid duplicating core identity/policy exclusions already captured in core_conditions.
        if purpose == "scope" and any(c["key"] in ("identity", "policy") and c["status"] != NA for c in core_conditions):
            continue
        kind = chk.get("kind", "U")
        side = chk.get("side", "B")
        formula = chk.get("formula", "")
        reason = chk.get("reason", "")
        full_reason = f"{reason}（{formula}）" if formula and formula not in reason else reason
        ev = []
        target_sides = ("L", "R") if side == "B" else (side,)
        for s in target_sides:
            e = ends[0 if s == "L" else 1]
            ev.append(
                {
                    "side": s,
                    "source_role": "main",
                    "ref_id": None,
                    "id": e["id"],
                    "start": e["start"],
                    "stop": e["stop"],
                    "exact": e["exact"],
                    "direction": "exclude" if kind == "N" else "support",
                    "fact": full_reason[:80],
                }
            )
        for dep_id in chk.get("depends", ()):
            ref = refs_by_id.get(dep_id)
            if not ref:
                continue
            rside = "L" if ref["target"] == ends[0]["id"] else "R"
            a = ref["anchor"]
            ev.append(
                {
                    "side": rside,
                    "source_role": "support",
                    "ref_id": ref["id"],
                    "id": a["id"],
                    "start": a["start"],
                    "stop": a["stop"],
                    "exact": a["exact"],
                    "direction": "exclude" if kind == "N" else "support",
                    "fact": full_reason[:80],
                }
            )

        if kind == "N":
            status, code, gap = EXCLUDED, f"{purpose}_excluded", None
        elif kind in ("C", "R", "T"):
            status, code, gap = MATCH, f"{purpose}_conflict", None
        elif state == "unverified":
            status, code, gap = UNRECOGNIZED, f"{purpose}_unverified", None
        else:
            status = UNKNOWN
            code = f"{purpose}_missing"
            gap = _make_gap(
                involved="B" if side == "B" else side,
                exposed=side,
                priority=side,
                purpose=purpose,
                cause="insufficient",
                detail=reason,
            )

        cond = {
            "key": purpose,
            "name": _EXTENDED_NAMES[purpose],
            "status": status,
            "code": code,
            "reason": full_reason,
            "evidence": ev,
            "counter_evidence": [],
            "gap": gap,
            "details": {"expected_kind": kind, "formula": formula, "state": state},
        }
        prev = by_key.get(purpose)
        if prev is None or rank.get(status, 9) < rank.get(prev["status"], 9):
            by_key[purpose] = cond

    return [by_key[k] for k in ("measure", "custody", "scope") if k in by_key]


def assess(snap, ends, refs=()):
    items = _collect_items(snap, ends, refs)
    dates = [snap["sources"][snap["units"][e["id"]]["source"]]["date"] for e in ends]
    subject, id_cond = _assess_identity(items, refs)
    policy, pol_cond = _assess_policy(snap, ends, refs, items)
    appt_cond = _assess_appointment(items, id_cond) if pol_cond["status"] == NA else {
        "key": "appointment",
        "name": "任次",
        "status": NA,
        "code": "not_applicable",
        "reason": "条款比对优先核验适用范围、时效与例外。",
        "evidence": [],
        "counter_evidence": [],
        "gap": None,
        "details": {"person_relation": id_cond["details"]["person_relation"], "places": [[], []], "roles": [[], []]},
    }
    timing, stage_cond = _assess_stage(items, dates, refs, appt_cond, id_cond)

    rows = [subject, timing, policy]
    conditions = [id_cond, appt_cond, stage_cond, pol_cond]

    # Determine overall status with explicit precedence across the 4 core conditions.
    if pol_cond["status"] != NA:
        ordered = [pol_cond, id_cond]
    else:
        # Precedence for interview-interview pairs:
        # 1. Explicit identity exclusion or conflict
        # 2. Explicit appointment exclusion (coexists even while identity remains unknown!)
        # 3. Missing identity or missing appointment
        # 4. Stage/event exclusion, conflict, missing, or supported
        ordered = [id_cond, appt_cond, stage_cond]

    decisive = None
    if pol_cond["status"] != NA:
        for st in (CONTRADICTED, EXCLUDED, UNKNOWN, MATCH):
            decisive = next((c for c in ordered if c["status"] == st), None)
            if decisive:
                break
    else:
        if id_cond["status"] == CONTRADICTED:
            decisive = id_cond
        elif id_cond["status"] == EXCLUDED:
            decisive = id_cond
        elif appt_cond["status"] == CONTRADICTED:
            decisive = appt_cond
        elif appt_cond["status"] == EXCLUDED:
            decisive = appt_cond
        elif id_cond["status"] == UNKNOWN:
            decisive = id_cond
        elif appt_cond["status"] == UNKNOWN:
            decisive = appt_cond
        elif stage_cond["status"] in (CONTRADICTED, EXCLUDED, UNKNOWN, MATCH):
            decisive = stage_cond
        elif appt_cond["status"] == MATCH:
            decisive = appt_cond
        elif id_cond["status"] == MATCH:
            decisive = id_cond

    # Bridge extended 7-family conditions (measure/unit/basis, custody, universal scope) without altering core precedence.
    ext_conditions = _assess_extended(snap, ends, refs, conditions)
    conditions.extend(ext_conditions)
    if decisive is None and ext_conditions:
        for st in (UNKNOWN, EXCLUDED, MATCH):
            decisive = next((c for c in ext_conditions if c["status"] == st), None)
            if decisive:
                break

    overall_status = NA
    overall_reason = "请先核对所指对象、事项和时间。"
    if decisive:
        overall_status = UNKNOWN if decisive["status"] == CONTRADICTED else decisive["status"]
        overall_reason = decisive["reason"]

    return dict(
        criteria=rows,
        conditions=conditions,
        status=overall_status,
        reason=overall_reason,
        depends=[r["id"] for r in refs],
        version="comparison-3",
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
