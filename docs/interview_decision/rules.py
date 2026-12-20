"""Read-only candidate mechanism, independent of the answer key. No production imports or writes."""

from __future__ import annotations

import re

CODES = {
    "异人": "N",
    "分任": "N",
    "调任": "N",
    "异段": "N",
    "异事": "N",
    "域外": "N",
    "期外": "N",
    "豁免": "N",
    "符合": "N",
    "异时": "T",
    "相反": "C",
    "差异": "R",
    "缺人": "U",
    "缺任": "U",
    "缺段": "U",
    "缺事": "U",
    "缺域": "U",
    "缺期": "U",
    "缺例": "U",
    "缺文": "U",
    "待查": "U",
}
UNCERTAIN = (
    r"不详|待核|不清楚|不确定|不一定|说不准|未核实|记不清|没说|无法确认|不知|是否|好像|可能|听说|[?？]"
)
DISTINCT = r"同名异人|同名不同人|两位同名|不是同一个?人|并非同一|另一个人|是两人|是两个人|两个人都叫|各是各|重名而已|仅仅同名|两份人事档案分属|名字一样人不同"
SAME = r"同一个人|是同一人|同一位|两处都指|前后都指|就是那位|本人后来|就是本人|同一个(?:职工|人事)档案|两处指同一"
TRANSFER = r"调往|调到|转去|转任|调任|转岗|从.{1,14}转到|从.{1,14}调来|转到|辞去.{1,20}改任|借调到"
JOBS = r"分别任职|两次任命|各自任命|两份任命|两次上任|两个岗位|分属两地|各自独立|分开任命|两地各|互不隶属|另一次任命"
UNIT = r"同一届|同一份任命|同一次任命|同一个岗位|同一轮|同一批|同一次|同一笔|同一场|同一事项|同一单位"
ID_NO = r"(?:工号|档案号|人员号|职工号|终身编号)(?:为|是|[:：])?([A-Z]?\d{2,})"
UNSTABLE = r"分开编|重编|复用|回收|另编|独立编|每年重|各编|不通用|各自编|换号|重新编|两套"
STEPS = {
    "测试": r"试运|试车|测试|试开|内测|试装|联调|空跑|调试|空转|空车|内部演练",
    "营业": r"对外营业|正式营业|正式开业|向公众|公开售票|正式售票|载客|正式投用|正式开放|接待顾客|正式运行",
    "申请": r"提交申请|递交|递表|递件|申报|交表",
    "受理": r"受理|收件登记|收件日",
    "批准": r"批准|审批通过|获批|批复",
    "拨付": r"下拨|拨付|拨款|转出|汇出",
    "到账": r"到账|入账|领到|到手|签收|实领",
    "施工": r"开工|动工|破土",
    "竣工": r"完工|竣工|验收",
    "签发": r"签发|发文",
    "施行": r"施行|生效",
}
UNKNOWN_STAGE = r"何种|不明|没交代|没说明|没说|不清楚|没有解释|未区分|说不准|记不清|不知道|不详|[?？]|不确定|无法判断|没有写"
YEAR = r"(?<!\d)(?:19|20)\d\d年"
LIMITS = r"仅限|只限|只对|仅对|只适用|仅适用|只管|不适用|不包括|不含|排除|以外|限于|属于|在册|名单"
EXCEPT = r"附表|附页|除外|例外|另有规定|另按|豁免|免予|免交|免缴|免费|免收|不用|无需|不受|但书"
DURATION = r"生效|起执行|施行|实施|不追溯|追溯|有效期|废止|到期|过渡期"
MISSING = r"遗失|缺页|散失|未提供|未找到|没带|丢了|缺失|不在卷|未附|未见|找不到|未收录|看不到"
NEG = r"从未|并未|没(?:有)?|从不|不曾|不需|不必|不予|无需|未曾|未按|免于|免收|禁止|不能|不得|不是|并非|未[曾在签交缴留领做参加去任]"
FACT = r"收取|交钱|交费|缴费|收费|签字|签名|登记|退还|返还|盖章|发给|发放|报到|投票|领取|参加|担任|当过|任过|批准|保管"
TRIGGERS = {
    "身份": DISTINCT + "|" + SAME + "|" + ID_NO + "|" + UNSTABLE,
    "任职": JOBS + "|" + TRANSFER + "|" + UNIT,
    "阶段": "|".join(STEPS.values()),
    "年代": YEAR,
    "范围": LIMITS,
    "例外": EXCEPT,
    "时效": DURATION,
    "否定": NEG,
    "不明": UNCERTAIN + "|" + MISSING,
}


def has(exp, text):
    return bool(re.search(exp, text))


def clues(q):
    return {
        k: {
            tag: list(dict.fromkeys(m[0] for m in re.finditer(p, t)))[:6]
            for tag, p in TRIGGERS.items()
            if has(p, t)
        }
        for k, t in q["rows"].items()
    }


def verdict(code, who="-", side="-", used=()):
    return dict(kind=CODES[code], reason=code, who=who, side=side, used=sorted(used))


def sides(xs):
    return xs[0] if len(xs) == 1 else "B"


def steps(t):
    clean = re.sub(r"(?:不是|并非|不算|不指|并不指|不是指|没有)(?:[^，。；、]{0,12})", "", t)
    return {key for key, r in STEPS.items() if has(r, clean)}


def year(t):
    return {int(s[:4]) for s in re.findall(YEAR, t)}


def signed(t):
    return has(NEG, t)


def facts(q, allowed=None):
    rows = q["rows"]
    return [
        "\n".join(t for k, t in rows.items() if k[0] == s and (k == s or allowed is None or k in allowed))
        for s in "LR"
    ]


def native(q):
    """Conservative regex and interval prototype. Access to visible rows only."""
    rows = q["rows"]
    a, b = facts(q)
    area = q["type"]
    refs = [k for k in rows if len(k) > 1]
    txt = "\n".join(rows.values())
    clear = "\n".join(t for t in re.split("[。，；\n]", txt) if not has(UNCERTAIN, t))

    def hit(code, who="-", side="-", use=None):
        return verdict(code, who, side, refs if use is None else use)

    if area in ("人物", "任职"):
        ids = [set(re.findall(ID_NO, t)) for t in (a, b)]
        shared = has("统一|同一套|全市|全省|终身|全县", txt) and not has(UNSTABLE, txt)
        distinct = has(DISTINCT, clear) or (shared and all(ids) and ids[0].isdisjoint(ids[1]))
        move = has(TRANSFER, clear) and not has("没有调|并未调|不是调|未调|未曾调|没有转", txt)
        same = move or has(SAME, re.sub(DISTINCT, "", clear)) or (shared and bool(ids[0] & ids[1]))
        if distinct and not same:
            return hit("异人", "D")
        if distinct:
            return hit("缺人", "?", "B")
        who = "S" if same else "?"
        if move and not has("同一次任命", txt):
            return hit("调任", who)
        if has(JOBS, clear) and not has("同一次任命", clear):
            return hit("分任", who)
        if not same:
            return hit(
                "缺人", "?", sides([s for s, t in zip("LR", (a, b)) if has(UNCERTAIN + "|" + UNSTABLE, t)])
            )
        if area == "任职" and not has(UNIT + "|唯一|首次|生平第一", clear):
            return hit("缺任", who, "B")
    else:
        who = "-"
    if area == "政策":
        if has("草案|征求意见|未发布|无正式文本", a):
            return hit("缺文", side="L")
        policy_year = year(a)
        action_year = year(b)
        if (
            has(DURATION, a)
            and len(policy_year) == 1
            and action_year
            and max(action_year) < min(policy_year)
            and not has("(?<!不)追溯", a)
        ):
            return hit("期外")
        if has("明确不在|不属.{0,9}范围|不在.{0,6}名单|并非.{0,8}对象", b) and has(LIMITS, a):
            return hit("域外")
        if has(MISSING, a):
            return hit("缺例" if has("免|例外", a) else "缺域", side="L")
        if has("日期不详|何时施行|生效日不|生效时间不", a):
            return hit("缺期", side="L")
        if has("哪一年|何时办理|年份不|记不清哪年", b):
            return hit("缺期", side="R")
        if has(UNKNOWN_STAGE + "|" + UNCERTAIN, b):
            return hit("缺域", side="R")
        if has(EXCEPT, a) and not has("无例外|不设例外|无免|不免|一律不得", a):
            keys = set(
                re.findall(
                    "周末|星期天|星期日|周日|节假日|残疾人|救援人员|学生|临时工|志愿者|本村人|老年人", a
                )
            )
            if any(k in b for k in keys) and not has("不是|不属于|不算|并非", b):
                return hit("豁免")
            return hit("缺例", side="R")
        if has("禁止|不得|严禁", a):
            return hit("符合" if signed(b) else "差异")
        if has("必须|应当|须|一律|应|要求", a) and has(FACT, b):
            return hit("差异" if signed(b) else "符合")
        return hit("缺域", side="B")
    if area == "阶段":
        if has("不同批|两批|并非同一|另一期|另一个项目|不同轮", clear):
            return hit("异事")
        sa, sb = steps(a), steps(b)
        if len(sa) == len(sb) == 1 and not (sa & sb):
            return hit("异段")
        if not (sa & sb):
            miss = [s for s, t, st in zip("LR", (a, b), [sa, sb]) if not st or has(UNKNOWN_STAGE, t)]
            return hit("缺段", side=sides(miss))
    if signed(rows["L"]) != signed(rows["R"]):
        return hit("相反", who)
    x, y = year(rows["L"]), year(rows["R"])
    if x and y and not (x & y):
        return hit("异时", who)
    return hit("缺事", who, "B")


def check_proof(q, op):
    """Only explicit risk checks; never infer a missing fact from a disagreement."""
    a, b = facts(q, op["used"])
    kind = op["kind"]
    reason = op["reason"]
    if kind == "U":
        return []
    problems = []
    if q["type"] in ("人物", "任职"):
        if op["who"] == "?" and reason != "分任":
            problems.append("身份未定")
        if reason == "异人" and op["who"] != "D" or reason == "调任" and op["who"] != "S":
            problems.append("身份与理由不符")
        if op["who"] == "S" and has(UNSTABLE, a + b) and not has(SAME + "|" + TRANSFER, a + b):
            problems.append("编号可能跨域或复用")
        if op["who"] == "S" and has(DISTINCT, a + b) and not has(UNCERTAIN, a + b):
            problems.append("有明确异人反证")
    if q["type"] == "政策":
        if has("草案|征求意见|未发布", a) and not has("正式发布|正式文本明确", a):
            problems.append("正式版本未立")
        if kind == "R" and has(MISSING, a) and has(EXCEPT, a):
            problems.append("适用附页缺失")
        if reason == "期外" and not has(DURATION + "|实施前|施行前|尚未执行|未生效", a + b):
            problems.append("未指明政策时效")
    if q["type"] == "阶段" and kind == "T":
        sa, sb = steps(a), steps(b)
        if len(sa) == len(sb) == 1 and not (sa & sb) and not has("同义|同一阶段|同一个环节", a + b):
            problems.append("动作尚未对齐")
    return problems


def compose(q, op):
    issues = check_proof(q, op)
    if not issues:
        return dict(op, issues=[])
    return dict(op, kind="U", reason="待查", side="B", issues=issues)
