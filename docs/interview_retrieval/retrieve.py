"""Candidate ranking has no case IDs, target passages, expected labels or withholding flags."""

import math
import re
from collections import Counter
from types import SimpleNamespace

import numpy as np

from docs.interview_semantics.long_review.diagnose import grams
from paper_rag.consistency import review, support

TYPES = {
    "人": "身份|档案号|终身|工号|同名|调来|转岗|另一位|分店|门店|同一人|名册",
    "阶段": "开工|完工|竣工|试放|首笔|批准|试用|开门|启用|是指|就是|算作|不算|进村|入账|指的|第一次|专指|这里说|受理|发出|验收|开放",
    "口径": "口径|结算|合计|实收|单户|每户|每人|代领|计酬|扣了|扣完|清点|终期|实际|没有例外|不含|只算|没补|全是|另买",
    "范围": "登记户|在册|覆盖|对象|列在|名单|普通|范围|适用|仅限|只管|原件|复印件|副本|符合|属于|临时|批次|正式学员|常规",
    "时效": "生效|施行|失效|废止|溯及|试行|有效|[0-9]{4}年|截止|年月",
    "例外": "除外|例外|豁免|附则|附表|救援|节假日|另行|特殊",
    "控制": "本人拿|钥匙|自行|交还|扣着|代存|取回|寄存|保管|归还|收走",
}
NOISE = re.compile(
    "问卷|旧稿|草稿|征求意见|印刷|封面|颜色|谁定的|纪念册|不知道|说不清|记不清|另张表|褪色|闹不清|照片|没写|字迹模糊|未归档|[？?]"
)


def facets(t):
    return {k for k, v in TYPES.items() if re.search(v, t)}


def role(t):
    if any(w in t for w in ("工号", "档案号", "门店", "终身")):
        return "identity"
    if re.search("本人拿|钥匙|扣着|取回|保管", t):
        return "event"
    return support.classify(t)


def legacy(s, edge, mode):
    # Drive the actual Reader.options implementation, with identical numeric unit addressing.
    ids = {k: f"{d['source']}.{d['unit']}" for k, d in s["units"].items()}
    orig = {v: k for k, v in ids.items()}
    units = {ids[k]: v for k, v in s["units"].items()}
    plan = SimpleNamespace(
        snap=dict(s, units=units), parts={k + "@0": dict(id=k, text=u["text"]) for k, u in units.items()}
    )
    reader = review.Reader(dict(supplement=mode), None)
    reader.pool = set(plan.parts)
    choices, blocked = reader.options(plan, tuple(ids[k] + "@0" for k in edge))
    return [orig[x["anchor"]["id"]] for x in choices], blocked


class Index:
    def __init__(self, snap, vectors, exclude=()):
        self.exclude = set(exclude)
        self.snap = snap
        self.u = snap["units"]
        self.text = {k: r["text"] for k, r in self.u.items()}
        self.grams = {k: grams(v) for k, v in self.text.items()}
        df = Counter(q for v in self.grams.values() for q in v)
        self.idf = {q: 1 + math.log((len(self.u) + 1) / (n + 1)) for q, n in df.items()}
        self.norm = {k: self.weight(v) ** 0.5 or 1 for k, v in self.grams.items()}
        self.vec = {k: vectors[s] for k, s in self.text.items()}

    def weight(self, keys):
        return math.fsum(self.idf.get(k, 0) for k in sorted(keys))

    def overlap(self, a, b):
        return self.weight(self.grams[a] & self.grams[b]) / (self.norm[a] * self.norm[b])

    def cosine(self, a, b):
        return float(
            self.vec[a] @ self.vec[b] / max(1e-8, np.linalg.norm(self.vec[a]) * np.linalg.norm(self.vec[b]))
        )

    def same(self, a, b):
        return self.u[a]["source"] == self.u[b]["source"]

    def gap(self, k, seed):
        return abs(self.u[k]["unit"] - self.u[seed]["unit"])

    def allowed(self, seed, edge):
        return [
            k
            for k in self.u
            if k not in edge and k not in self.exclude and self.same(k, seed) and len(self.text[k]) <= 420
        ]

    def channels(self, seed, edge):
        other = next(x for x in edge if x != seed)
        pool = self.allowed(seed, edge)

        def order(f):
            return sorted(pool, key=lambda k: (-f(k), self.gap(k, seed), k))

        lex = order(lambda k: self.overlap(seed, k))
        vec = order(lambda k: self.cosine(seed, k))
        ranks = [{k: i for i, k in enumerate(z, 1)} for z in (lex, vec)]
        rrf = order(lambda k: sum(1 / (10 + r[k]) for r in ranks))
        bridge = order(lambda k: 0.55 * self.overlap(other, k) + 0.45 * self.overlap(seed, k))
        local = sorted(pool, key=lambda k: (self.gap(k, seed), k))[:4]
        top = list(dict.fromkeys(rrf[:7] + lex[:4] + vec[:4] + bridge[:4] + local))
        return dict(lex=lex, vec=vec, rrf=rrf, pool=top)

    def shortlists(self, edge, scorer):
        pools = {k: self.channels(k, edge) for k in edge}
        pairs = {}
        for seed, z in pools.items():
            text = self.text[seed]
            query = (
                "核对这两处陈述，寻找澄清对象、范围、时点、动作、例外或数量口径的原始依据。"
                + text
                + " "
                + self.text[next(x for x in edge if x != seed)]
            )
            scores = scorer(query, [self.text[x] for x in z["pool"]])
            z["bge"] = [
                k for _, k in sorted(zip(scores, z["pool"], strict=True), key=lambda t: (-t[0], t[1]))
            ]
            for rank, k in enumerate(z["pool"]):
                rrf = 11 / (11 + z["rrf"].index(k))
                bge = 5 / (5 + z["bge"].index(k))
                t = self.text[k]
                common = max(self.overlap(k, x) for x in edge)
                relevance = (
                    0.26 * rrf
                    + 0.20 * bge
                    + 0.27 * min(1, common * 3)
                    + 0.20 * bool(facets(t))
                    + 0.07 * (self.gap(k, seed) == 1)
                    - 0.30 * bool(NOISE.search(t))
                )
                pairs[k] = [relevance, seed, facets(t), float(scores[rank])]

        def pick(seeds, n):
            chosen = []
            for _ in range(n):
                available = [k for k, v in pairs.items() if k not in chosen and v[1] in seeds]
                if not available:
                    break

                def score(k):
                    val, side, types, _ = pairs[k]
                    prev = [p for p in chosen if pairs[p][1] == side]
                    repeat = max((self.overlap(k, x) for x in prev), default=0)
                    used = set().union(*(pairs[t][2] for t in prev))
                    extra = 0.09 * bool(types - used) if prev else 0.15
                    return val + extra - 0.29 * repeat

                chosen.append(min(available, key=lambda k: (-score(k), k)))
            return chosen

        methods = {n: [pools[x][n][0] for x in edge] for n in ["lex", "vec", "rrf", "bge"]}
        methods["side6"] = [k for x in edge for k in pools[x]["rrf"][:3]]
        methods["joint6"] = pick(edge, 6)
        methods["weighted6"] = [k for x in edge for k in pick([x], 3)]
        methods["even"] = [pick([x], 1)[0] for x in edge]
        methods["joint"] = methods["joint6"][:2]
        methods["flex"] = []
        for k in methods["joint6"]:
            val, side, types, _ = pairs[k]
            if val < 0.50 or NOISE.search(self.text[k]) or not types:
                continue
            if any(self.same(k, z) and self.overlap(k, z) > 0.60 for z in methods["flex"]):
                continue
            methods["flex"].append(k)
            if len(methods["flex"]) == 2:
                break
        return methods
