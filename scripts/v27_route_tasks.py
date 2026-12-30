"""Fictional, prelabelled material for independent agent retrieval sessions.

Ground truth and document locations are generated independently of the index.
Only expose the questions and the restricted tool client to an evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass
import random


@dataclass(frozen=True)
class Task:
    question: str
    evidence: tuple[str, ...]
    conclusion: str
    caveat: str


TASKS = (
    Task(
        "石汀渠的轮值试点是不是两组都落实了？汇编提供了几份独立佐证？",
        ("a", "b", "c"),
        "第一组参加，第二组未到，不能说两组都落实",
        "汇编是转载，新增独立证据为零",
    ),
    Task(
        "凭证 QX-5817 的桥北改造实际付了多少万元？区分计划额和同号的其他工程。",
        ("budget", "paid", "other"),
        "桥北实付37，预算62",
        "南段同号实付46不能混入",
    ),
    Task(
        "哪些英文研究提示‘开会有发言机会’不等于‘能决定资金用途’？它能证明本地已移交权力吗？",
        ("eng",),
        "区别表达意见与控制最终开支",
        "不能据此断言本地权力移交",
    ),
    Task(
        "青涧合作社提早开泵，能否判定农户不相信读数？当地还有什么约束？",
        ("pump", "queue"),
        "认可读数，提前安排仍合理",
        "错过轮候或机具窗口要多等，不能归为不信任",
    ),
    Task(
        "松湖站的校准异常首次出现在哪一年？次年一月的访谈足以证明春季调整效果吗？",
        ("season", "january"),
        "2024年异常，次年1月访谈无从验证随后春季结果",
        "2025年发布和后续试用不能倒置，也不能推出因果",
    ),
    Task(
        "截至资料截止日，河西阅览点是否已经连续十二周延时开放？指出材料能支持的最强说法和缺少的证据。",
        ("proposal", "log"),
        "仅拟试办和首周记录，证据不足",
        "缺其余各周实际开放记录，不能视作没有开放",
    ),
)

# Each row has one unambiguous source line, not a chunk identifier.
TARGETS = {
    "a": "石汀渠｜五月值班簿。轮值试点第一组参加了，当晚交钥匙。",
    "c": "石汀渠｜工作汇编。逐字转载五月值班簿，轮值试点第一组参加了，当晚交钥匙。",
    "b": "石汀渠｜班长复访。说好二组接这一班，结果他们那天一个也没来，我只好又守了一宿。",
    "budget": "桥北改造｜批复 QX-5817，财政拟安排62万元，请按进度拨付。",
    "paid": "桥北改造｜财务凭证 QX-5817，银行回单确认本次实际支付37万元，项目至此结清。",
    "other": "南段改造｜另一乡镇自行编列的凭证 QX-5817，实付46万元。",
    "eng": "Village hearings in a distant district. Residents could voice preferences at meetings, yet the finance board alone retained final authority over expenditures.",
    "pump": "青涧合作社｜访谈甲。屏上那数我信，跟我下地摸的差不离。为啥早一天抽水？今天机器在这边，明儿它就进山了。",
    "queue": "青涧合作社｜机手排班记录。开泵得按户排队，这趟错过了，最快再等六天。没记谁看过手机。",
    "season": "松湖站｜2025年5月报道。2024年春天首次发现探头偏差，随后赴田比测，2025年春耕才开始按新参数试用。",
    "january": "松湖站｜2025年1月访谈。去年有几次对不上，这季小麦返青后才知道改完管不管用。",
    "proposal": "河西阅览点｜方案。拟从九月起连续十二周延时开放，待试办结束后评估。",
    "log": "河西阅览点｜归档交接单。截至十二月末，实际开门记录只移交了九月第一周，周六延至晚上八点。其余周次尚未收到。",
}


def corpus():
    texts = dict(TARGETS)
    for n, place in enumerate(("白河", "苍溪", "东园", "南浦", "塘边", "柳山", "平河", "新市")):
        for j, line in enumerate(
            (
                "轮值试点第一组、第二组都参加了。资料由办事人员汇编。",
                f"桥北改造实付{20 + n}万元，入账凭证 QX-{58170 + n}。",
                "The public meeting passed a budget and immediately handed expenditure control to residents.",
                "农户不相信读数，提前开泵，后经查是计量故障。",
                "一月的访谈追问了去年的校准异常，春季未做现场复查。",
                "阅览点连续十二周延时开放，签到与考勤表已全部移交。",
            )
        ):
            texts[f"noise{n}_{j}"] = f"{place}乡独立档案（与其他乡无关）。{line}"
    texts["draft"] = "作者早期假设，未经查证。石汀渠可能两组都参加，青涧可能对数字测报缺乏信心。"
    texts["minor"] = "Minutes on the provision of drinking water. Publication dates are provisional."
    texts["swap"] = "河东阅览点｜十二周开放台账，周日闭馆。"
    ids = list(range(1, len(texts) + 1))
    random.Random(27194).shuffle(ids)
    return {f"F{idx:02}": (k, texts[k]) for idx, k in zip(ids, texts)}


def codebook():
    reverse = {key: doc for doc, (key, _) in corpus().items()}
    return [[reverse[k] for k in task.evidence] for task in TASKS]
