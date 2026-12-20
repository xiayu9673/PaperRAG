"""Bounded local candidate search. Inputs are only the two visible, frozen sources."""

from __future__ import annotations

import math
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass

from paper_rag.evidence_store import check, fingerprint
from paper_rag.model_cache import BGE_MODEL_NAME, default_cache_status

from . import gaps, scope, support

VERSION = "scope-rank-3"
CONDITIONS = {
    "identity": "身份|任职|调任|转岗|档案号|工号|同名|同一人|另一个|前任|继任|校区|分店",
    "stage": "阶段|动工|竣工|指的是|说的是|意思是|我说的|这里说|是指|试用|试车|试开|调试|试行|载客|对外|正式|拨付|实领|进账|入账|签收|受理|审批|首次|第一批",
    "measure": "口径|每户|每人|最终|实收|单户|人均|合计|一共|计酬|结算|补发|代领|扣除|扣完|登记证|没有例外|汇总|总数",
    "scope": "范围|对象|列在|登记册|名单上|本地|常住|仅限|登记户|在册|适用|覆盖|只管|名单|属于|原件|原本|正本|抄件|副本|复印件",
    "date": r"(?:19|20)\d{2}年|有效|生效|施行|起实施|起执行|截止|执行日期|开始执行|废止|溯及|失效|追溯|期限|生效日|起点|自.+?执行",
    "exception": "例外|附则|除外|免除|另行|豁免|附表|特殊|节假日|但书",
    "custody": "寄存|保管|收走|交还|钥匙|控制|本人取|拿回|扣留|扣着|归还",
    "question": "[？?]|问的是|请问",
}
NOISE = re.compile(r"复述|草稿|征求意见|旧稿|问卷|照片|纪念册|褪色|字体|封面|是什么颜色|谁定的|另张表|[？?]")
PROTECTED = re.compile(
    r"[\d０-９一二三四五六七八九零〇十百千万两]+(?:户|人|元|月|年|日|号|匹|件|公斤|斤|箱|天|捆|卷|小时)?|"
    r"无|不|未|没|禁止|除外|例外|必须|应当|仅|每户|合计|实际|至少|最多|临时|正式|申请|受理|审批|动工|完工|竣工|试行|试车|试用|调试|拨付|实领|报名|签收|原件|复印件|[?？]"
)


def topics(t):
    return {
        a[i : i + n]
        for a in re.findall(r"[\u3400-\u9fffA-Za-z]+", t)
        for n in (2, 3, 4)
        for i in range(len(a) - n + 1)
    }


def features(t):
    return {p for p, pattern in CONDITIONS.items() if re.search(pattern, t)}


def chunks(text):
    """Never join adjacent unselected units. Return offsets into the original unit."""
    a = 0
    while a < len(text):
        b = min(a + support.LIMIT, len(text))
        if b < len(text):
            best = max(text.rfind(c, a + 120, b) for c in "。？！；\n")
            if best != -1:
                b = best + 1
        if text[a:b].strip():
            yield a, b
        a = b


def ref_key(e):
    return (e["id"], e["start"], e["stop"])


def intersects(a, b):
    return a["id"] == b["id"] and a["start"] < b["stop"] and b["start"] < a["stop"]


def repetition_key(text):
    # A single changed name in a long passage is material. Similarity can lower
    # the ranking, but only layout, punctuation and isolated fillers may collapse.
    text = re.sub(r"(?:^|(?<=[，。；,]))\s*(?:嗯+|呃+|唔+)[，、,\s]+", "", text)
    clean = re.sub(r"[\s，。！：；、“”]|(?<!\d)[,.]|[,.](?!\d)", "", text)
    return clean, tuple(PROTECTED.findall(text))


def duplicate(a, b):
    return repetition_key(a) == repetition_key(b)


@dataclass(frozen=True)
class Segment:
    uid: str
    start: int
    stop: int
    text: str
    distance: int
    partial: bool


class LocalIndex:
    """Small per-ledger in-memory cache. Never reuse embeddings across different selections or revisions."""

    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.cache = OrderedDict()

    def vectors(self, key, rows, main):
        import numpy as np

        model = self.engine.embedder
        cache_key = fingerprint([VERSION, key, model.model_name, [(r.uid, r.start, r.stop) for r in rows]])
        with self.lock:
            if cache_key not in self.cache:
                vec = np.vstack(
                    [
                        model.embed_documents([r.text for r in rows[i : i + 64]])
                        for i in range(0, len(rows), 64)
                    ]
                )
                check(len(vec) == len(rows) and np.isfinite(vec).all())
                vec = vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-9)
                # Do not keep unbounded long-document arrays resident.
                if vec.nbytes <= 24 * 1024**2:
                    self.cache[cache_key] = vec
                    while len(self.cache) > 4:
                        self.cache.popitem(last=False)
            else:
                self.cache.move_to_end(cache_key)
                vec = self.cache[cache_key]
            q = np.asarray(model.embed_documents([main])[0])
            return (vec @ (q / max(1e-9, np.linalg.norm(q)))).tolist()

    def search(
        self,
        snap,
        ends,
        *,
        identity,
        excluded=(),
        semantic=False,
        side=None,
        purpose=None,
        more=False,
        allowed=None,
    ):
        check(side in (None, "L", "R") and (not purpose or purpose in support.PURPOSES))
        check(not more or side, "请先选择要补查的一端。")
        results = []
        summary = []
        available = default_cache_status(self.engine.config.model_cache_dir) if semantic else {}
        for i, seed in enumerate(ends):
            name = "LR"[i]
            if side and side != name:
                continue
            u = snap["units"][seed["id"]]
            source = snap["sources"][u["source"]]
            rows = []
            preceding = {
                repetition_key(snap["units"][e["id"]]["text"][e["start"] : e["stop"]])
                for e in excluded
                if snap["units"][e["id"]]["source"] == u["source"] and (allowed is None or e["id"] in allowed)
            }
            copies = 0
            for uid in source["units"]:
                if uid in {e["id"] for e in ends} or (allowed is not None and uid not in allowed):
                    continue
                row = snap["units"][uid]
                for a, b in chunks(row["text"]):
                    if any(intersects({"id": uid, "start": a, "stop": b}, e) for e in excluded):
                        continue
                    if preceding and repetition_key(row["text"][a:b]) in preceding:
                        copies += 1
                        continue
                    rows.append(
                        Segment(
                            uid,
                            a,
                            b,
                            row["text"][a:b],
                            row["unit"] - u["unit"],
                            len(row["text"]) > support.LIMIT,
                        )
                    )
            info = {
                "side": name,
                "examined": len(rows),
                "long": sum(r.partial for r in rows),
                "selected": 0,
                "duplicates": copies,
                "semantic": False,
                "rerank": False,
            }
            summary.append(info)
            if not rows:
                continue
            scores = None
            if available.get("qwen") and self.engine.embedder.model_name == "Qwen/Qwen3-Embedding-0.6B":
                try:
                    scores = self.vectors(
                        [identity, u["source"], source["rev"], fingerprint(source["units"])],
                        rows,
                        seed["exact"],
                    )
                    info["semantic"] = True
                except Exception:  # noqa: BLE001 - optional local model; do not log private inputs
                    scores = None
            rerank = None
            if (
                available.get("bge")
                and self.engine.config.reranker.enabled
                and self.engine.reranker.model_name == BGE_MODEL_NAME
            ):
                rerank = self.engine.reranker.score
            selected = rank(
                rows, seed["exact"], ends[1 - i]["exact"], scores, rerank, purpose, info, 6 if more else 3
            )
            for n, (r, reasons, groups) in enumerate(selected, 1):
                anchor = scope.end(snap, r.uid, r.text, r.start)
                kind = (
                    purpose
                    if purpose and purpose in groups
                    else support.classify(r.text, not source["group"])
                )
                results.append(
                    dict(
                        **anchor,
                        target=seed["id"],
                        side=name,
                        rank=n,
                        distance=r.distance,
                        partial=r.partial,
                        purpose=kind,
                        signals=sorted(groups),
                        why=reasons,
                    )
                )
            info["selected"] = len(selected)
        return {
            "options": sorted(results, key=lambda v: (v["rank"], v["side"])),
            "summary": summary,
            "version": VERSION,
            "semantic_requested": semantic,
        }


def rank(rows, main, other, vector, rerank, purpose, info, limit):
    terms = [topics(r.text) for r in rows]
    counts = Counter(x for group in terms for x in group)

    def weight(xs):
        return math.fsum(
            (len(x) - 1) * math.log((len(rows) + 2) / (counts.get(x, 0) + 1)) for x in sorted(xs)
        )

    left, right = topics(main), topics(other)
    same = left & right
    signature = features(main + " " + other)
    if gaps.document_custody(main) or gaps.document_custody(other):
        signature.add("custody")
    facets = [features(r.text) for r in rows]
    explanation = re.compile(
        "意思是|说的是|指的是|我说的|就是指|这里说|专指|不包括|不包含|不是指|不含|以.{1,10}为准|列在|按.{1,8}计算|自.{1,8}(?:施行|执行|生效)"
    )
    exception = re.compile("缺页|缺失|遗失|残缺|无法确认|无法区分|例外|除外|豁免")
    norm = [max(1, weight(t) ** 0.4) for t in terms]
    lex = [weight(t & left) / n for t, n in zip(terms, norm, strict=True)]
    cross = [(2 * weight(t & same) + weight(t & right) * 0.6) / n for t, n in zip(terms, norm, strict=True)]

    def order(f):
        return sorted(
            range(len(rows)), key=lambda j: (-f(j), abs(rows[j].distance), rows[j].uid, rows[j].start)
        )

    channels = [order(lex.__getitem__), order(cross.__getitem__)]
    if vector is not None:
        channels.append(order(vector.__getitem__))
    scores = Counter()
    for ch, channel in enumerate(channels):
        for n, k in enumerate(channel, 1):
            # A zero-overlap tie is not a vote. Otherwise the nearest unrelated
            # passages get two artificial rank boosts just for their position.
            if ch == 0 and not lex[k] or ch == 1 and not cross[k]:
                continue
            scores[k] += 1 / (10 + n)
    fusion = order(lambda k: scores[k])
    pool = set(fusion[:10])
    for ch in channels:
        pool.update(ch[:5])
    pool.update(i for i, r in enumerate(rows) if abs(r.distance) <= 2 and r.start == 0)
    if purpose:
        pool.update([i for i in fusion if purpose in facets[i]][:8])

    # Specific conditions can occur far from the topic noun, especially in an
    # annex or in a later answer which only repeats the action and date.
    def link_strength(i):
        t = rows[i].text
        overlap = lex[i] + cross[i]
        focus = bool(facets[i] & signature - {"date", "question"}) or bool(explanation.search(t))
        return (1 + focus) * overlap

    explicit = [
        i
        for i in fusion
        if (explanation.search(rows[i].text) or exception.search(rows[i].text))
        and (lex[i] or cross[i] or facets[i] & signature)
    ]
    pool.update(explicit[:5])
    pool.update(sorted(explicit, key=link_strength, reverse=True)[:4])
    priority = [i for i in fusion if i in pool]
    ranks = {}
    if rerank and priority:
        try:
            q = "寻找能说明所指人物、阶段、口径、适用范围和例外的依据。" + main[:280] + " " + other[:180]
            raw = rerank(q, [rows[i].text for i in priority])
            check(len(raw) == len(priority) and all(math.isfinite(t) for t in raw))
            ranks = {
                i: n
                for n, i in enumerate(
                    sorted(priority, key=dict(zip(priority, raw, strict=True)).get, reverse=True)
                )
            }
            info["rerank"] = True
        except Exception:  # noqa: BLE001 - disclose fallback, not private context
            ranks = {}
    scored = {}
    for i in priority:
        r = rows[i]
        near = abs(r.distance) == 1
        relevant = bool(lex[i] or cross[i])
        hints = (facets[i] & signature) - {"date", "question"}
        matched = purpose and purpose in facets[i]
        similar = vector is not None and i in channels[-1][:4]
        explains = bool(explanation.search(r.text)) and (relevant or near or similar)
        conditioned = bool(facets[i] - {"question", "date"}) and relevant
        caveat = bool(exception.search(r.text)) and bool(relevant or similar or hints)
        if not (near or relevant or matched or hints or similar or explains or caveat):
            continue
        if duplicate(main, r.text):
            continue
        reasons = []
        if near:
            reasons.append("相邻问答" if r.distance < 0 and "question" in facets[i] else "紧邻主句")
        if relevant:
            reasons.append("涉及相同表述")
        if matched:
            reasons.append("符合待补条件")
        if similar:
            reasons.append("语义接近")
        if explains:
            reasons.append("解释或限定原意")
        if caveat:
            reasons.append("例外或缺件")
        if hints:
            reasons.append("相关条件")
        base = 0.26 * scores[i] * 11 / len(channels) + 0.20 * (5 / (5 + ranks[i]) if ranks else 0)
        base += (
            0.30 * min(1, (lex[i] + cross[i]) / 6)
            + 0.14 * bool(facets[i] - {"question", "date"})
            + 0.12 * near
        )
        base += 0.10 * bool(hints) + 0.29 * bool(matched) - 0.23 * bool(NOISE.search(r.text))
        if not relevant and near and not hints and not explains and not caveat and not similar:
            base *= 0.55
        base += 0.12 * conditioned + 0.06 * bool(
            re.search("档案|名单|登记册|编号|合计|单独|生效|施行|有效|例外|占有|钥匙", r.text) and relevant
        )
        base += (
            0.18 * explains
            + 0.15 * caveat
            + 0.17 * similar
            + 0.09 * (near and relevant)
            + 0.20 * (near and bool(explains or caveat))
        )
        if relevant and "custody" in facets[i] and re.search("留|收|证|交|保管|放|退|存", main + other):
            base += 0.18
            reasons.append("保管与取回")
        if (
            relevant
            and re.search("生效|施行|实施|执行|追溯|溯及|有效期", r.text)
            and re.search("规定|办法|条|公告|文号|日期|适用|起点|《", main + other)
        ):
            base += 0.20
            reasons.append("时效线索")
        if not reasons or (not near and base < 0.18):
            continue
        scored[i] = (base, reasons)
    reasons_saved = {k: v[1] for k, v in scored.items()}
    selected = []
    while scored and len(selected) < limit:
        previous = set().union(*(facets[k] for k in selected))

        def gain(i, previous=previous):
            repeated = max(
                (len(terms[i] & terms[k]) / max(1, len(terms[i] | terms[k])) for k in selected), default=0
            )
            if any(PROTECTED.findall(rows[i].text) != PROTECTED.findall(rows[k].text) for k in selected):
                repeated *= 0.4
            return scored[i][0] + 0.09 * bool(facets[i] - previous) - 0.29 * repeated

        top = min(scored, key=lambda k: (-gain(k), abs(rows[k].distance), k))
        selected.append(top)
        repeated = [k for k in scored if k != top and duplicate(rows[k].text, rows[top].text)]
        info["duplicates"] += len(repeated)
        for k in [top, *repeated]:
            del scored[k]
    # Reconstruct explanations without ever disclosing scores or raw text outside the requested range.
    return [(rows[i], reasons_saved[i], facets[i]) for i in selected]
