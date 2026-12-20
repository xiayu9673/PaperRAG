"""Bounded local shortlisting. Similarity is a reading hint, never evidence of a contradiction."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from heapq import nlargest

from pypinyin import lazy_pinyin

from paper_rag.evidence_store import check
from paper_rag.model_cache import default_cache_status

from .scope import comparable, end

VERSION = "local-3"
STOP = set(
    "这个 那个 不是 这里 我们 他们 时候 是在 还有 后来 时候 觉得 说的 但是 之后 还是 有的 怎么 一直 就是 可以 开始 需要 规定 每个 当时 只有 规定 应当 申请 办理 我家 去年 今年 明年 前年 去了 现在 他们 时候 所以 没有 一次 两次 一天".split()
)
NEG = re.compile("没有|没|并非|否认|从未|不|未曾|无人|不曾|没收|没人")
RANGE = re.compile(
    "所有|任何|没人|没有人|一律|全[部员额都]|每[户个家人]|只有|都[没未已]|无一|至少|全退|一[分钱张个滴].{0,5}[也都没不]"
)
MAYBE = re.compile(
    "不确定|记不[清住]|听说|可能|不记得|没听过|没有见过|好像|似乎|据说|不敢说|没听说|不知道|想不起来|没见过|搞不清|分不清"
)
REPAIR = re.compile("不对[，。]|哦不|说错|口误|改口|不是没|并非没|不是不|没说不")
ORG = re.compile(r"办公室|管理局|委员会|公司|服务站|中心|联合社|指挥部|合作社|村委|简称|厂办|街道办|安置办")
PHASES = (
    "申请|申报",
    "批准|获批|批复",
    "招标",
    "试行|试点|试运行|试种|试用|试营业",
    "推行|推广|普及|扩大实施",
    "正式运营|正式运行",
    "挂牌",
    "开闸",
    "关闸",
    "交付|交货",
    "意向|洽谈|谈成",
    "试工",
    "返工",
    "拨款|拨付",
    "到账|收款",
    "签约|签订",
    "竣工|完工",
    "启动|启用|投用|正式开",
    "公示",
    "发放",
    "预算",
    "实付",
)
CLOCK = re.compile(
    r"(?:(?P<y>[12][0-9]{3}|[一二][零〇一二三四五六七八九]{3})年|(?P<rel>今年|去年|前年|明年))?(?:(?P<m>1[0-2]|[1-9]|十[一二]?|[一二三四五六七八九])月)?(?:(?P<d>[0-3]?\d|[一二三]?十[一二三四五六七八九]?|[一二三四五六七八九])[日号])?"
)
NUM = str.maketrans("〇零一二两三四五六七八九", "001223456789")


def _number(s):
    if not s:
        return None
    v = s.translate(NUM)
    if "十" in v:
        a, b = v.split("十")
        return int(a or 1) * 10 + int(b or 0)
    return int(v)


def _date(s, anchor):
    if re.search(r"农历|阴历|至|年到|月到|年前|年后|年左右|年间|年[—~-]", s):
        return None
    if not re.search("年|月|日|号", s):
        return None
    found = [m for m in CLOCK.finditer(s) if m[0]]
    if (
        len(found) == 2
        and found[0]["y"]
        and found[1]["rel"]
        and re.search("访谈|回忆|采访", s[found[0].end() : found[1].start()])
    ):
        anchor = str(_number(found[0]["y"]))
        found = found[1:]
    if len(found) != 1:
        return None
    m = found[0]
    yr = _number(m["y"])
    if m["rel"]:
        if not anchor:
            return None
        yr = int(anchor[:4]) + {"今年": 0, "去年": -1, "前年": -2, "明年": 1}[m["rel"]]
    month, day = _number(m["m"]), _number(m["d"])
    if day is not None and (not month or not 1 <= day <= 31):
        return None
    return yr, month, day


def pieces(snap):
    result = {}
    for key, unit in snap["units"].items():
        a = 0
        s = unit["text"]
        while a < len(s):
            b = min(len(s), a + 420)
            if b < len(s):
                cut = max(s.rfind(z, a + 200, b) for z in "。！？；\n")
                if cut >= 0:
                    b = cut + 1
            if s[a:b].strip():
                result[f"{key}@{a}"] = dict(id=key, offset=a, text=s[a:b])
            a = b
    return result


def _grams(text):
    return {
        z[i : i + 2]
        for z in re.findall(r"[\u3400-\u9fff]{2,}", text)
        for i in range(len(z) - 1)
        if z[i : i + 2] not in STOP
    }


def _sounds(text):
    sounds = {}
    for m in re.finditer(r"[\u3400-\u9fff]{3,}", text):
        py = lazy_pinyin(m[0])
        if len(py) == len(m[0]):
            for i in range(len(py) - 2):
                sounds[tuple(py[i : i + 3])] = m.start() + i
    return sounds


# These are cues for paired reading, never instructions to change a transcript.
ORG_END = re.compile(r"[\u3400-\u9fff]{1,6}(?:办|中心|委|局|处|站|所|厂|公司|联社|联合社|协会|银行|院|学校)")
AMBIGUITY = re.compile(
    r"说不清|不知.{0,8}[哪几谁]|哪一?[根个位家]|搞不清|没弄清|年份没|只知道姓|两个姓|念起来都|名字没|指不准|分不清|两个都叫"
)
HEARSAY = re.compile("听说|传言|据说|有人传")
DOUBLE_NEG = re.compile("没有.{0,4}漏|没一个|没有一个|一个.{0,5}都没|无一[不未]|没人没")
EXCEPTION = re.compile(
    "未|没|漏|至少|只有|只做|另收|实际|仍|还在|上了?锁|过夜|留下|交.{0,4}费|收了|直到|一结|才|跑了|多收|少收|收费|花钱|收取|缴费"
)
QUANTITY = re.compile(
    r"([一二三四五六七八九两十\d]{1,3})(人|户|名|个|家|张|份|次|元|顿|件|笔|趟|公里|千米|公顷|亩|小时|天|日|吨|公斤)"
)
BATCH_TAG = re.compile(r"第?([一二三四五六七八九十\d甲乙丙丁]+)(期|批|组|队|排|轮|次)")


def _different_batch(a, b):
    def tags(s):
        return {
            (number.translate(NUM), name)
            for number, name in BATCH_TAG.findall(s)
            if number != "一" or ("第一" + name) in s
        }

    aa, bb = tags(a), tags(b)
    for name in {n for _, n in aa} & {n for _, n in bb}:
        if not {x for x, n in aa if n == name} & {x for x, n in bb if n == name}:
            return True
    for suffix in ("岸", "桥", "片", "村", "区"):
        left, right = (set(re.findall("[东西南北]" + suffix, s)) for s in (a, b))
        if left and right and not left & right:
            return True
    return False


# Compare the subject and the unit of a statement before suggesting a conflict.
_LIFE_EVENT = re.compile("入职|出生|退休|上班|任职|就职|调任|毕业|到岗|入学|当选|去世")
_JOBS = re.compile("工人|维修工|护林员|职员|会计|财会|教师|教书|医生|司机|秘书|主任|村长|厂长|书记|校长|队长")
_PLACES = re.compile(r"([\u3400-\u9fff]{2})(村|镇|县|厂|乡|街道|社区)")
_BOUND = re.compile(
    r"(至少|不低于|不少于|不得少于|最多|不得多于|不超过|至多)[^\d一二三四五六七八九两十，。；、！？]{0,6}"
    + QUANTITY.pattern
)


def _subject_mismatch(a, b):
    if re.search("重名|同名|同姓同名|不是一个人|是两个人|两个同姓", a + " " + b):
        return True
    if not (_LIFE_EVENT.search(a) and _LIFE_EVENT.search(b)):
        return False
    roles = [set(_JOBS.findall(t)) for t in (a, b)]
    places = [set(_PLACES.findall(t)) for t in (a, b)]
    return any(x and y and x.isdisjoint(y) for x, y in (roles, places))


def _policy_risk(policy, example):
    # A difference in the numbers is compatible when the rule is only a bound.
    for bound, n, unit in _BOUND.findall(policy):
        if n.count("十") > 1:
            continue
        observed = [_number(q) for q, u in QUANTITY.findall(example) if u == unit and q.count("十") <= 1]
        if len(observed) == 1:
            low = bound in ("至少", "不低于", "不少于", "不得少于")
            return observed[0] < _number(n) if low else observed[0] > _number(n)
    if not re.search("规定|一律|不得|必须|须|应当|应|禁止|严禁|免费|不收费|限于|不可", policy):
        return False
    if re.search("一次性|一次付清", policy) and re.search(
        "分期|陆续|分[了作成]?[^，。]{1,6}(次|月|年|批)|一次次", example
    ):
        return True
    if (
        re.search("严禁|不得|禁止", policy)
        and re.search("留存|扣|押|保管", policy)
        and re.search("压在|留下|押在|扣下|扣留|留了", example)
    ):
        return True
    if re.search("点|时|小时|分钟", policy) and re.search("提前|晚了|没到|推迟|延后|早退", example):
        return True
    if re.search("免收|免费|不收费|不得收", policy) and re.search(
        "没[有收交]*[钱费]|免费|不收[费钱]", example
    ):
        return False
    return bool(EXCEPTION.search(example))


def _suggest(a, b, sa, sb, shared, sounds, term, similarity):
    joined = a + " " + b
    if re.search(
        "两个村|不同的|无关|不是同一|不同地方|和.{0,6}分开|跟.{0,12}不同", joined
    ) or _subject_mismatch(a, b):
        return []
    common = len(shared)
    lexical = common / max(1, min(len(_grams(a)), len(_grams(b))))
    related = lexical >= 0.08 or common >= 2 or similarity >= 0.76
    if not sa["group"] or not sb["group"]:
        policy, example = (a, b) if not sa["group"] else (b, a)
        if (not related and similarity < 0.66) or re.search("旧规定|更新前|没有超过", joined):
            return []
        if _policy_risk(policy, example):
            return [("R", "有制度要求和执行线索。请先核对适用对象和时间，再对照实际做法。")]
        return []
    if term and not re.search("是两个人|不同的人", joined):
        return [("A" if ORG.search(joined) else "V", "两端出现词表中的不同写法，请核对是否同一对象。")]
    if not related and not (similarity >= 0.66 and AMBIGUITY.search(joined)):
        return []
    if (AMBIGUITY.search(joined) and (common >= 2 or similarity >= 0.66)) or (
        HEARSAY.search(a) and HEARSAY.search(b)
    ):
        return [("U", "指代、时间或消息来源不明，建议回听或查档。")]
    if re.search("两个人|不同的人|旧规定|更新前", joined) or MAYBE.search(joined) or REPAIR.search(joined):
        return []
    if _different_batch(a, b):
        return []
    stages = [{p for p in PHASES if re.search(p, s)} for s in (a, b)]
    if all(stages) and not stages[0] & stages[1]:
        return []
    if bool(re.search("补抽|补号|补办|补发", a)) != bool(re.search("补抽|补号|补办|补发", b)):
        return []
    hints = []
    dates = [_date(t, src["date"]) for t, src in ((a, sa), (b, sb))]
    if (common >= 2 or similarity >= 0.78) and all(dates) and any(i != j for i, j in zip(*dates) if i and j):
        hints.append(("T", "时间写法不一致，请核对是否同一事件、同一阶段。"))
    if ORG.search(joined) and all(ORG_END.search(s) for s in (a, b)) and a != b:
        hints.append(("A", "涉及相近机构称谓，请区分简称、上下级和历史名称。"))
    elif sounds and shared and not re.search("去年.{0,60}今年|今年.{0,60}去年", joined):
        hints.append(("V", "有连续同音异字，需结合人物身份、地点和时间核对。"))
    if re.search("我觉得|我想|只想|打算|计划|最后没有|没参加", joined):
        return hints
    personal = re.compile(
        "我(?:自己)?(?:没|没有|也|曾|不曾|有|还)?(?:参加|去过|去|见过|听过|到过|看过|办过|同意)"
    )
    if all(
        (personal.search(t) or re.search(r"我.{0,7}(?:来过|去过|见过|参加过|听过)", t)) for t in (a, b)
    ) and not RANGE.search(joined):
        return hints

    def negative(s):
        return bool(NEG.search(s) and not DOUBLE_NEG.search(s))

    def quantities(s):
        return {name: _number(value) for value, name in QUANTITY.findall(s) if value.count("十") <= 1}

    x, y = quantities(a), quantities(b)
    numeric = any(x[k] != y[k] for k in x.keys() & y.keys() if k != "个") and lexical >= 0.18
    exception = (
        RANGE.search(joined)
        and (common >= 2 or similarity >= 0.76)
        and (
            negative(a) != negative(b)
            or any(
                re.search("全|都|一律|任何|只有", s) and re.search("例外|另外|至少|个人|另有|一半", t)
                for s, t in ((a, b), (b, a))
            )
        )
    )
    competing = any(
        re.search("全[都部]|一律|都交|都由|统[一归]", s) and re.search("自己|个人|自行|各自|另有", t)
        for s, t in ((a, b), (b, a))
    ) and (common >= 2 or similarity >= 0.76)
    # Back-channel answers and questions cannot establish an incompatible account alone.
    if any(len(t.strip(" ，。！？、…")) < 5 or t.endswith(("？", "?")) for t in (a, b)):
        return hints
    if (
        numeric
        or exception
        or competing
        or (negative(a) != negative(b) and (lexical >= 0.18 or similarity >= 0.79))
        and common >= 2
    ):
        hints.append(("C", "两段的数量、否定、范围或例外线索不同，需核对主体和口径。"))
    return hints


def candidates(snap, engine, semantic=False):
    parts = pieces(snap)
    keys = list(parts)

    def src(i):
        return snap["sources"][snap["units"][parts[i]["id"]]["source"]]

    def ok(i, j):
        return comparable(snap, parts[i]["id"], parts[j]["id"])

    grams = {i: _grams(p["text"]) for i, p in parts.items()}
    sounds = {i: _sounds(p["text"]) for i, p in parts.items()}
    index = defaultdict(list)
    terms = defaultdict(set)
    # A file-specific alias may match the literal canonical spelling in a different file.
    # Never apply the alias itself to the other file.
    targets = {
        t["canonical"] for s in snap["sources"].values() for t in s["terms"] if t["alias"] and t["canonical"]
    }
    for i, t in parts.items():
        terms[i].update((word, 0) for word in targets if word in t["text"])
        for w in sorted(grams[i]):
            index[w].append(i)
        for term in src(i)["terms"]:
            word, alias = term["canonical"], term["alias"]
            if alias and word and alias != word:
                for j, s in enumerate((word, alias)):
                    if s in t["text"]:
                        terms[i].add((word, j))
        for w, j in sorted(terms[i]):
            index[w, j].append(i)
    ranks = {}
    picked = set()

    def add(i, j):
        edge = tuple(sorted((i, j)))
        if edge in ranks:
            return
        x, y = edge
        share = grams[x] & grams[y]
        lex = sum(math.log(1 + len(keys) / len(index[w])) for w in sorted(share)) / max(
            1, min(len(grams[x]), len(grams[y]))
        )
        match = any((name, 1 - k) in terms[y] for name, k in terms[x])
        ranks[edge] = (lex + int(match) * 5, match)

    # Select by rare shared words and term aliases. Bound very common buckets before scoring.
    for i in keys:
        for w in sorted(grams[i], key=lambda w: (len(index[w]), w))[:16]:
            for j in index[w][:48]:
                if ok(i, j):
                    add(i, j)
        for name, k in sorted(terms[i]):
            for j in index[name, 1 - k][:48]:
                if ok(i, j):
                    add(i, j)
    by = defaultdict(list)
    for edge, (v, _) in ranks.items():
        for i in edge:
            by[i].append((v, edge))
    for rows in by.values():
        picked.update(k for v, k in nlargest(2, rows))
    similarities = {}
    if semantic:
        import numpy as np

        check(
            default_cache_status(engine.config.model_cache_dir)["qwen"]
            and engine.embedder.model_name == "Qwen/Qwen3-Embedding-0.6B",
            "本机向量模型尚未就绪，请取消语义补查，或先安装匹配的本地模型。",
        )
        matrix = engine.embedder.embed_documents([parts[i]["text"] for i in keys])
        matrix = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)
        group = [src(i)["group"] for i in keys]
        for a in range(0, len(keys), 48):
            for m, row in enumerate(matrix[a : a + 48] @ matrix.T, a):
                row[np.array([g == group[m] for g in group])] = -np.inf
                for j in np.argpartition(-row, min(1, len(row) - 1))[:2]:
                    if np.isfinite(row[j]):
                        add(keys[m], keys[j])
                        edge = tuple(sorted((keys[m], keys[j])))
                        picked.add(edge)
                        similarities[edge] = float(row[j])
    hits = []
    for i, j in sorted(picked):
        a, b = parts[i]["text"], parts[j]["text"]
        sound = any(
            a[sounds[i][q] : sounds[i][q] + 3] != b[sounds[j][q] : sounds[j][q] + 3]
            for q in sounds[i].keys() & sounds[j].keys()
        )
        for kind, why in _suggest(
            a, b, src(i), src(j), grams[i] & grams[j], sound, ranks[i, j][1], similarities.get((i, j), 0)
        ):
            ends = []
            for part in (parts[i], parts[j]):
                ends.append(end(snap, part["id"], part["text"], part["offset"]))
            hits.append(dict(ends=ends, kind=kind, reason=why, actor="local"))
    return {
        "menu": [list(x) for x in sorted(picked)],
        "hits": hits,
        "parts": len(parts),
        "vector": semantic,
        "version": VERSION,
    }
