"""Frozen, self-contained long transcripts. Only the named fictional fixtures are inputs."""

from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED = 660421
PROJECTS = ("山渡", "南圩")
WORDS = 504
PAGES = 112
FAMILY = {"X02": "身份与退休", "X11": "内测与营业", "X16": "实物数量", "X20": "政策缺页", "X24": "间接保管"}
CONTEXT = ("near", "far", "withheld")


@dataclass(frozen=True)
class Example:
    code: str
    label: str
    left: str
    right: str
    cue_a: str
    cue_b: str

    @property
    def family(self):
        return self.code.split(".")[0]

    @property
    def policy(self):
        return self.family in ("X20", "X24")


def cases():
    rows = [
        Example(*z.split("|"))
        for z in (HERE / "cases.txt").read_text(encoding="utf8").splitlines()
        if z and not z.startswith("#")
    ]
    assert len(rows) == len(set(x.code for x in rows)) == 25
    orig = [
        r.split("|")
        for r in (HERE.parent / "unseen.txt").read_text(encoding="utf8").splitlines()
        if r and not r.startswith("#")
    ]
    for x in rows:
        if x.code.endswith(".0"):
            assert orig[int(x.family[1:]) - 1][1:] == [x.label, x.left, x.right]
    return rows


def sig(obj):
    if not isinstance(obj, bytes):
        obj = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(obj).hexdigest()


# Topic-adjacent background is deliberately unscored. Vocabulary variation is
# controlled across layouts. No models or real records are used to generate it.
SUBJECTS = [
    (
        "粮食保管员 辅导员 财务员 乡医 司机 组长 校长 售货员 维修师傅 检验员",
        "离开原来的岗位 办理正式退休 申请病退 交接账本 调到仓库 借调到技术组 做临时工 退到二线 开始代班 回来帮忙",
        "那时的合影按办公室排座次，跟后来编的名册不一样 常有人把老师傅和接班人叫成同一个小名 保管员按车间发牌子，到了别的车间还得重办 退休手续跟最后一天上班隔了一段日子 你说的姓范的那一位跟我同在工会",
    ),
    (
        "售票厅 露天剧场 配给系统 车间 小卖部 新厂 房管窗口 垃圾站 站台 线上平台",
        "封闭测试 接待首位顾客 内测 首次试车 对外开张 完成验收 对公众营业 试用 启动旧设备 开放登记",
        "头一次试机大家没买票，来的都是本单位的人 我手里的日期记在广告背面，也可能是预告发出的日子 刚开的时候先让住在附近的人来试 用的这个名后来又挂到新楼上去了 试办的那几天有人守着门，新来的都得在本子上签字",
    ),
    (
        "发放点 粮库 老织厂 备料仓 供应站 纺织铺 摊位 互助社 供销组 门市部",
        "领秋布 分配农具 核对尺码 发防寒布 领取棉线 登记人数 折算整匹 按户清点 结算出库 记录余料",
        "一匹布和一卷布是两种算法，布头还有损耗 后来的单子按户记，存根上写的却是件数 我家那份领回家才剪开的，几个孩子各拿一截 一张领条上有时会写两户，份额各算各的 有的布头拿去换线团，原账不能跟零售账混算",
    ),
    (
        "交费窗口 救助站 村办公室 办证处 集体农场 果农协会 水务所 合作点 农技站 邮务站",
        "核对补助 查找名单 填报申请 查看附页 申请减免 打印通知 检查适用条件 登记收款 领取回执 查询旧规定",
        "通知有好几份，窗口换过地方，新旧纸张都压在一块 一开始贴出来的范围和补充的名单有差别 附表上有编号，缺了一页要先去找原件 我只记得按户交过材料，款项是后来才打下来的 有人说听过这个办法，能不能套到这里得另查",
    ),
    (
        "茶场值班室 资料室 保管窗口 运输队 办事厅 临时站点 借阅柜 仓库 证件室 厂务室",
        "缴回证件 复印材料 保留原件 搁在柜里 封存单据 取回年检单 交给经办人 暂存登记簿 带走副本 借用抽屉",
        "柜子里有员工自己的物件，哪些是柜台管的得看钥匙 抽屉上贴过两次标签，别把隔壁桌那份也算进来 进门时给了我一张纸，离开前还得把它交还 复印件和原件一样大，纸色不同 那时钥匙交班要写时间，谁接了班谁签字",
    ),
]


def background(rng, i):
    pick = lambda s: rng.choice(s.split())
    name = "".join(
        rng.choice(s)
        for s in (
            "桂潮田书碧栖朱雪江南台石泉平木龙鹤安林柏青白古金兴刘范庄",
            "庄滩岛台街岭谷桥营市圩树城郊港坪口埠山园柳江湖寺湾堤乡",
        )
    )
    site = pick("村 镇 街道 乡 开发区 老街 片区")
    role, act, note = SUBJECTS[i % len(SUBJECTS)]
    who = pick(role)
    action = pick(act)
    detail = pick(note)
    year = rng.randint(1993, 2025)
    day = pick("头几天 春耕前 到了秋后 正赶上集市 三月里 初冬 快过年时 刚收过麦子 那年夏天 端午前后")
    if i % 6 == 0:
        return f"你谈到{name}{site}的{who}，想再请你说说{year}年{day}{action}这回事。你自己在不在场？当年留下的照片、发票或者登记本，现在还有人知道存在哪儿吗？"
    first = pick(
        "我记得 刚才谈到 老人说 大家常提起 你问的那件事，得从 我第一次去 我后来专门去过 关于这件事我去问过"
    )
    last = pick(
        "要我说还得对一遍当时的原始记录 这事跟我家后来碰到的情况不完全一样 当年有人记在挂历边上，那一页我没找着 有空可以再问原来分管的几位，那天他们都在 后来填统计表时，大家也没统一用哪个时间 拍照时特意在旁边放了当天的报纸 这是我那次瞧见的经过，其他场次我就说不准了"
    )
    return f"{first}{name}{site}，{year}年{day}，{who}正忙着{action}。{detail}。{last}。"


def plans(site, layout):
    assert layout in CONTEXT
    rng = random.Random(SEED + site)
    docs = {i: [background(rng, n + i * 1003) for n in range(WORDS)] for i in range(3)}
    docs[3] = [
        f"第{i + 1}条　{rng.choice(['申请', '延期', '变更', '核查', '移交', '年审'])}业务的{rng.choice(['表格', '附件', '回执', '交接单', '副本'])}按分区另行登记，适用对象见本项说明。{rng.choice(['办理人须核对材料的版本', '填写时请注明收件部门', '归档时间以受理单为准', '本条不调整其余项目'])}。"
        for i in range(PAGES)
    ]
    locations = {}
    blocked = defaultdict(set)
    selected = [(i, x) for i, x in enumerate(cases()) if i % 2 == site]
    # Distinct positions, different interview groups. Swap the same two turns
    # to move relevant context without adding material to either layout.
    free = {i: list(range(8, len(doc) - 6)) for i, doc in docs.items()}
    for j, (i, x) in enumerate(selected):
        left = j % 3
        right = 3 if x.policy else (left + 1 + (j // 3) % 2) % 3
        ends = []
        for k, (d, txt, context) in enumerate(((left, x.left, x.cue_a), (right, x.right, x.cue_b))):
            at = rng.choice(free[d])
            close = at + (-1 if (j + k) % 2 == 0 else 1)
            far = rng.choice([u for u in free[d] if abs(u - at) >= 15])
            free[d] = [u for u in free[d] if abs(u - at) > 5 and abs(u - far) > 4]
            cue = far if layout == "far" else close
            docs[d][at] = txt
            docs[d][close] = context
            if layout == "far":
                docs[d][close], docs[d][far] = docs[d][far], docs[d][close]
            if k == 1 and layout == "withheld":
                blocked[d].add(cue)
            ends.append((d, at, cue))
        locations[x.code] = ends
    for x in (item for _, item in selected):
        assert sum(a.count(x.left) for a in docs.values()) == 1
        assert sum(a.count(x.right) for a in docs.values()) == 1
    return docs, locations, blocked


def files(docs):
    for i, body in docs.items():
        if i == 3:
            yield "03_政策与档案/模拟办法.txt", "\n\n".join(body)
        else:
            rows = []
            for n, line in enumerate(body):
                t = 17 * n + 3
                speaker = "访谈员" if line.endswith("？") else "受访者"
                rows.extend([f"{speaker} {t // 3600:02}:{t // 60 % 60:02}:{t % 60:02}", line])
            yield f"复访 {i + 1}.txt", "\n".join(rows)
