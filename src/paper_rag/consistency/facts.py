"""Local, reproducible facts for one verified pair. Never look outside its selected intervals."""

from __future__ import annotations

import re

from paper_rag.evidence_store import check, fingerprint

from . import gaps, scope, support

VERSION = "facts-1"
ACTS = {
    "statement": "陈述",
    "answer": "回答",
    "negative": "否定陈述",
    "question": "提问",
    "uncertain": "不确定",
    "hearsay": "转述",
    "hypothesis": "假设",
    "mixed": "语气待辨",
    "rule": "条款",
}
STATUS = {
    "supported": "有可比依据",
    "excluded": "有排除依据",
    "conflict": "有反证",
    "missing": "缺少依据",
    "unparsed": "规则未能判读",
    "unavailable": "本轮不可用",
    "stale": "依据失效",
    "required": "尚待核实",
    "unverified": "待核对",
    "settled": "已核实",
}
LABELS = {
    "identity": "身份与任职",
    "stage": "事件阶段",
    "date": "时间",
    "measure": "数量与单位",
    "basis": "统计口径",
    "scope": "适用范围",
    "exception": "例外条款",
    "custody": "实际控制",
    "event": "事项",
    "question": "提问与回答",
    "modality": "约束强度",
    "negative": "否定",
    "batch": "批次",
}
USE = {"statement", "answer", "negative", "rule"}
NUM = r"[零〇一二两三四五六七八九十百千\d]{1,12}"
UNITS = r"公斤|厘米|千克|毫升|元|块钱|斤|匹|卷|扎|捆|提|盒|箱|桶|袋|车|件|包|只|瓶|张|把|个|册|套|辆|台|升|吨|米|份|床|条|支|根|双|罐|本|枚"
AMOUNT = re.compile(rf"(?<![\d.点])(?P<number>{NUM})(?P<unit>{UNITS})(?!月|人|星期|小时)")
MARKS = {
    "measure": AMOUNT,
    "basis": re.compile(
        rf"每一?户|每家|每人|每位|人均|户均|总共|合计|一共|累计|总计|平分|代领|实领|实收|实发|发放|实付|登记户|预发|{NUM}(?:个独立户|个家庭|位登记人|个人|户|家|人)"
    ),
    "batch": re.compile(rf"第{NUM}批|同一?批|首批|本批|首轮|本轮|第{NUM}轮|结清|补发"),
    "date": re.compile(
        rf"(?:{NUM}|今|去|前|明|当|同)年(?:{NUM}月(?:{NUM}[日号])?)?|{NUM}(?:个月|月|日|天|周|晚|点|时)|同期|当日|当时|期间|生效|施行|有效|废止|追溯"
    ),
    "identity": re.compile(
        r"(?:工号|档案号|履历号|编号)\s*(?:是|为)?[A-Za-z0-9一二三四五六七八九十零〇]{1,12}|同名|同一人|另一位|重名|调职|调任|调到|调来|调进|借调|任职|继任|上任|退休|入职|就职|任用|转岗|离职|两人|前任"
    ),
    "stage": re.compile(
        "申请|受理|审批|批准|递交|办理|获批|动工|竣工|首次|第一次|头一次|公开|对外|职工试用|内部|演练|调试|空车|空载|内测|试运行|试营业|试运营|售票|营业|载客|开通|开门|开放|售货|销售|拨付|到账|实收|签收|实领"
    ),
    "scope": re.compile(
        "家庭|户籍|临时|常住|登记|在册|适用|仅限|范围|覆盖|名册|名单|附表|附页|附录|附件|对象|每户|全体|一律|所有|全部|不在|包括|只限|缺页|缺失"
    ),
    "exception": re.compile("除外|例外|另行|另按|豁免|免除|免收|免缴|不含|不适用|延期|减免|缺页|残缺"),
    "custody": re.compile(
        "原件|原本|正本|原证|复印件|副本|扫描件|抄件|暂存|存放|寄存|保管|扣留|取回|交还|持有|拿着|控制|归还|留存|钥匙|开锁|开柜|抽屉|柜里|锁在"
    ),
    "modality": re.compile(
        "不允许|不得|严禁|禁止|不准|必须|应当|应发|应给|须|可领取|允许|可以|上限|至多|最多|至少|不低于|不超过"
    ),
    "negative": re.compile(
        r"不存在|没(?:有|能|拿到|领到|签收)?|未曾|未能|从未|不(?:是|算|含|在|属|适用|得)|并非|而非|绝非"
    ),
}
CUE = re.compile(r"^(?:问|答|提问|回答|采访者|采访人|访谈员|采访员|受访者|[QＡAＱ])\s*[:：]\s*", re.I)
SPLIT = re.compile(r"[^。！？?!；;\r\n]+(?:[。！？?!；;]+[”’」』]*)?|[。！？?!；;]+")
DOUBT = re.compile(
    r"说不清|说不准|没讲清|没说清|没记下|没记录|不清楚|无法确认|不确定|记不清|不记得|不知道|没搞清|难说|未核实|没核实|没核对|未核对|没解释|未解释|没查到|无法区分|不能确认|是否.{0,12}不详|不明|也许|好像|可能|大概|大约"
)
QUESTION = re.compile(
    r"^请问|^想问|^能否|^是不是|^(?:是否|有没有|到底|何时|几时|哪年|多少)|怎么回事|吗[。？！?]?$|呢[。？！?]?$|[?？]"
)
UNANSWERED = re.compile(
    r"(?:提问者|采访者|采访人|访谈员|有人|记者).{0,24}(?:问过|追问|询问|问).{0,36}"
    r"(?:没有回答|未回答|未作答|没有作答|没人能确认|无人确认|没回答|没作答|没有回应|未回应)"
)


def voice(text, policy=False):
    """A question is topical context. Preserve written replies, uncertainty and attribution."""
    lead = CUE.match(text)
    token = lead[0].strip().lower().rstrip("：: ") if lead else ""
    core = text[lead.end() :] if lead else text
    if re.search("难道|怎么可能|岂不是|谁不知道|这还不|怎么会不|怎么能说", core):
        return "mixed"
    if token in {"问", "提问", "q", "ｑ", "访谈员", "采访者", "采访人", "采访员"} or QUESTION.search(core):
        if re.search("不确定|说不清|没查到|没记下|不知道|未核实|不详|我不记得", core) and not re.search(
            "[?？]", core
        ):
            return "uncertain"
        return "question"
    if UNANSWERED.search(core):
        return "question"
    if re.search("说错了|口误|更正一下|刚才说反了|听错了|记岔了", core):
        if re.search(r"(?:查过|核实|经核对).{0,10}(?:是|为)", core):
            return "statement"
        return "mixed"
    if policy:
        return "rule"
    if DOUBT.search(core):
        return "uncertain"
    if re.search("听说|听人说|有人说|有人讲|据说|据称|传言|据传|别人讲|好像有人", core):
        return "hearsay"
    if re.search("如果|假定|假如|要是|打算|准备要|计划(?:给|发|拿|于|在)", core):
        return "hypothesis"
    if token in {"答", "a", "ａ", "回答", "受访者"}:
        return "answer"
    if MARKS["negative"].search(core):
        return "negative"
    return "statement"


def split(text):
    """Yield original offsets, including a reply following an unpunctuated interviewer turn."""
    for match in SPLIT.finditer(text):
        s = match[0]
        cuts = [
            0,
            *[
                m.start()
                for m in re.finditer(r"(?<=[\s，,])(?=(?:问|答|提问|回答|访谈员|受访者|[QA])\s*[:：])", s)
            ],
            len(s),
        ]
        for a, b in zip(cuts, cuts[1:]):
            body = s[a:b].strip()
            if body:
                offset = match.start() + a + len(s[a:b]) - len(s[a:b].lstrip())
                yield offset, body


def extract(snap, ends, refs, *, run, pair):
    """Each clause and captured value points to a single original interval, never a joined quotation."""
    rows = []
    sources = [(i, e, None) for i, e in enumerate(ends)]
    for r in refs:
        idx = next(i for i, e in enumerate(ends) if e["id"] == r["target"])
        sources.append((idx, r["anchor"], r))
    for i, anchor, r in sources:
        uid = anchor["id"]
        unit = snap["units"][uid]
        src = snap["sources"][unit["source"]]
        dep = r["id"] if r else None
        policy = src["edition"] == "policy"
        check(scope.end(snap, uid, anchor["exact"], anchor["start"]) == anchor, support.INVALID)
        for offset, t in split(anchor["exact"]):
            start = anchor["start"] + offset
            selected = scope.end(snap, uid, t, start)
            act = voice(t, policy)
            key = fingerprint(
                [VERSION, run, pair, "LR"[i], dep, unit["source"], src["rev"], src["edition"], selected]
            )
            fields = []
            for field, pattern in MARKS.items():
                for hit in pattern.finditer(t):
                    fields.append(
                        dict(field=field, start=start + hit.start(), stop=start + hit.end(), word=hit[0])
                    )
            rows.append(
                dict(
                    key=key,
                    side="LR"[i],
                    anchor=selected,
                    source=unit["source"],
                    rev=src["rev"],
                    edition=src["edition"],
                    ref=dep,
                    act=act,
                    fields=sorted(fields, key=lambda x: x["start"]),
                )
            )
    return rows


def classify_requirements(history, valid):
    """Keep explicit research requirements separate from inferred conditions and parser uncertainty."""
    out = []
    for req in gaps.collect(history):
        if req.get("withdrawn"):
            continue
        if req.get("primary") or req.get("support_id") in valid:
            state = "settled"
        elif req.get("support_id") or req["cause"] == "unverified":
            state = "stale"
        elif req["cause"] in ("permission", "limit", "unselected", "incomplete"):
            state = "unavailable"
        else:
            state = "missing"
        out.append(
            dict(
                side=req["side"],
                purpose=req["purpose"],
                state=state,
                required=req["required"],
                cause=req["cause"],
                ref=req.get("support_id") if state == "settled" else None,
            )
        )
    return out


def analyze(snap, ends, refs, *, run, pair, history=(), retired=()):
    from .semantics import Judge

    clauses = extract(snap, ends, refs, run=run, pair=pair)
    active = {r["id"] for r in refs}
    explicit = classify_requirements(history, active)
    judge = Judge(clauses, ends, snap)
    result = judge.result()
    # A clause always points to its own single interval. For a derived check, remove
    # unneeded links only if the identical conclusion is reproducible without them.
    # Beyond the normal menu size keep the entire, conservative dependency set.
    if 0 < len(refs) <= 12:

        def same(item):
            return tuple(item[k] for k in ("kind", "side", "purpose", "reason", "formula", "state"))

        cache = {}
        for step in result["checks"]:
            remaining = set(active)
            for link in reversed(refs):
                reduced = remaining - {link["id"]}
                key = frozenset(reduced)
                if key not in cache:
                    sample = [c for c in clauses if not c["ref"] or c["ref"] in reduced]
                    cache[key] = Judge(sample, ends, snap).result()["checks"]
                proof = next((c for c in cache[key] if same(c) == same(step)), None)
                if proof is not None:
                    remaining = reduced
                    step.update(facts=proof["facts"], depends=proof["depends"])
    blocked = any(r["required"] and r["state"] != "settled" for r in explicit)
    if blocked:
        result.update(kind="U", reason=gaps.REQUIRED)
    return dict(
        version=VERSION, clauses=clauses, explicit=explicit, blocked=blocked, retired=list(retired), **result
    )


def record(view):
    """Compact non-authoritative replay. No model input, voice, free notes or copied text."""
    result = {k: view[k] for k in ("version", "kind", "reason", "blocked", "checks")}
    result["positions"] = [
        dict(
            key=r["key"],
            side=r["side"],
            ref=r["ref"],
            act=r["act"],
            unit=r["anchor"]["id"],
            start=r["anchor"]["start"],
            stop=r["anchor"]["stop"],
        )
        for r in view["clauses"]
    ]
    return result


def validate_record(record, allowed, snap, run, pair):
    check(isinstance(record, dict) and record.get("version") == VERSION, support.INVALID)
    check(
        record.get("kind") in ("C", "N", "T", "R", "U") and isinstance(record.get("reason"), str),
        support.INVALID,
    )
    refs = [r for r in pair["supports"] if r["id"] in allowed]
    byid = {r["id"]: r for r in refs}
    positions = {}
    for pos in record["positions"]:
        check(pos["act"] in ACTS and pos["side"] in ("L", "R"), support.INVALID)
        main = pair["ends"]["LR".index(pos["side"])]
        ref = byid.get(pos["ref"])
        check(pos["ref"] is None or ref and main["id"] == ref["target"], support.INVALID)
        outer = ref["anchor"] if ref else main
        uid = pos["unit"]
        check(
            uid == outer["id"]
            and type(pos["start"]) is int
            and type(pos["stop"]) is int
            and outer["start"] <= pos["start"] < pos["stop"] <= outer["stop"],
            support.INVALID,
        )
        source = snap["units"][uid]["source"]
        src = snap["sources"][source]
        text = snap["units"][uid]["text"][pos["start"] : pos["stop"]]
        anchor = scope.end(snap, uid, text, pos["start"])
        key = fingerprint(
            [VERSION, run, pair["id"], pos["side"], pos["ref"], source, src["rev"], src["edition"], anchor]
        )
        check(pos["key"] == key and key not in positions, support.INVALID)
        positions[key] = pos
    for step in record["checks"]:
        check(step["kind"] in ("C", "N", "T", "R", "U") and isinstance(step["formula"], str), support.INVALID)
        check(set(step["facts"]) <= positions.keys(), support.INVALID)
        check(
            set(step["depends"]) == {positions[key]["ref"] for key in step["facts"] if positions[key]["ref"]},
            support.INVALID,
        )
        check(
            step["state"] in STATUS and step["purpose"] in support.PURPOSES and step["side"] in gaps.SIDES,
            support.INVALID,
        )
        check(set(step["depends"]) <= allowed and isinstance(step["reason"], str), support.INVALID)
