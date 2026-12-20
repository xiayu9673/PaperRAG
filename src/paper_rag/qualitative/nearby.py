"""Local, bounded candidate retrieval. Similarity never decides equivalence."""

from __future__ import annotations

import heapq
import math
import re
import unicodedata
from collections import Counter, defaultdict

import numpy as np

# Generic writing variants for recall only. Never strip negation or modality.
TERMS = (
    (r"本人|亲自|亲身|自行|自己", "本人"),
    (r"代理办理|替人办理|代为办理|代办", "代办"),
    (r"替人递交|代为递交|代交|代送|转交|代递", "代交"),
    (r"提出异议|表达异议|反映意见|提意见|表达意见", "提议"),
    (r"递交|提交|交付", "提交"),
    (r"来回|往返", "往返"),
    (r"补充材料|补交材料|补件", "补件"),
    (r"耗费时间|时间花费|时间成本|耗时", "耗时"),
    (r"开销|费用|花费|支出", "费用"),
    (r"村干部|村级干部", "村干部"),
    (r"不必|无需|不用|免于", "不必"),
)
FLAGS = (
    ("否定或豁免", r"没|不|无|未|免|否|拒|取消|缺乏|失去|难以|受阻"),
    ("自愿或强制", r"自愿|主动|自行选择|自选|自己愿意"),
    ("强制要求", r"必须|强制|被迫|不得不|非.{1,6}不可|要求本人|只得"),
    ("转述或不确定", r"听说|据说|转述|传闻|记不清|不确定|不详|可能|存疑|不明|未明"),
    ("本人和他人", r"本人|亲自|自己|自身|自交"),
    ("时点", r"此前|之前|前期|先前|事前|定表前|实施前|改革前|过去|旧制|[班稿案]前"),
    ("意愿与行动", r"意愿|希望|计划|想要|打算|意向|准备"),
    ("规定与执行", r"纸面|文件|政策|按规|规定|制度|办法要求"),
    ("个体与整体", r"普遍|全村|全部|所有|全体|每户|家家|人人"),
    ("持续时间", r"长期|长时间|永久|常年|持续多年|经常性"),
    ("单项与总量", r"合计|累计|总体|总额|总量|总数|总收入|总支出|总成本|总时长|总人数"),
)


def normalize(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def wording(s):
    value = normalize(s)
    for pattern, repl in TERMS:
        value = re.sub(pattern, repl, value)
    return value


def features(text):
    t = wording(text)
    return {t[i : i + n] for n in (1, 2, 3) for i in range(len(t) - n + 1)}


def signals(a, b):
    first = a["name"] + " " + a.get("definition", "")
    second = b["name"] + " " + b.get("definition", "")
    warnings = [
        tag
        for tag, pattern in FLAGS
        if bool(re.search(pattern, first)) != bool(re.search(pattern, second))
    ]
    # A shared event with opposite relative timing is a boundary signal,
    # including short free-form event names that are absent from the lexicon.
    for before, after in ((first, second), (second, first)):
        if any(
            event + suffix + "后" in after
            for event in re.findall(r"(?=([\u3400-\u9fff]{2})(?:之|以)?前)", before)
            for suffix in ("", "之", "以")
        ):
            if "时点" not in warnings:
                warnings.append("时点")
            break
    if set(re.findall(r"\d+", first)) != set(re.findall(r"\d+", second)):
        warnings.append("数字")
    if (
        a.get("parent_id") != b.get("parent_id")
        and "parent_id" in a
        and "parent_id" in b
    ):
        warnings.append("所属层级")
    if normalize(a["name"]) == normalize(b["name"]) and a.get("definition") != b.get(
        "definition"
    ):
        warnings.append("同名但定义不同")
    return warnings


def relation(a, b, warnings, score):
    """An ordering aid, deliberately separate from the evidence or any merge."""
    first, second = wording(a["name"]), wording(b["name"])
    opposite = {"否定或豁免", "自愿或强制", "强制要求", "时点", "持续时间"}
    if opposite.intersection(warnings):
        return "可能相反"
    if "同名但定义不同" in warnings or any(w != "所属层级" for w in warnings):
        return "相关待辨"
    if (
        a.get("parent_id") == b["id"]
        or b.get("parent_id") == a["id"]
        or (
            first != second
            and min(len(first), len(second)) >= 2
            and (first in second or second in first)
        )
    ):
        return "可能上下位"
    if not warnings and (first == second or score >= 0.42):
        return "可能同义"
    return "相关待辨"


def rank(rows, embedder=None, limit=80, ignored=()):
    """Bounded lexical neighbours; semantic matrix is streamed in row blocks."""
    if len(rows) < 2:
        return [], False
    names = [wording(r["name"]) for r in rows]
    labels = [features(s) for s in names]
    definitions = [features(r.get("definition", "")[:220]) for r in rows]
    # A term in one name can be expressed only in the other's definition.
    # Discount common characters and require multiple points of overlap.
    combined = [set(wording(r["name"] + r.get("definition", "")[:220])) for r in rows]
    frequencies = Counter(ch for tokens in combined for ch in tokens)
    weights = {ch: 1 + math.log(len(rows) / n) for ch, n in frequencies.items()}
    mass = [math.fsum(weights[ch] for ch in tokens) for tokens in combined]
    index = defaultdict(list)
    desc_index = defaultdict(list)
    anchors = defaultdict(list)
    literal = defaultdict(list)
    for i, tokens in enumerate(labels):
        for token in tokens | combined[i]:
            index[token].append(i)
        for anchor in rows[i].get("_anchors", ()):
            anchors[anchor].append(i)
        for token in definitions[i]:
            if len(token) >= 2:
                desc_index[token].append(i)
        literal[names[i]].append(i)
    vectors = None
    if embedder is not None:
        texts = [r["name"] + "。" + r.get("definition", "")[:220] for r in rows]
        vectors = np.asarray(embedder(texts), dtype=np.float32)
        if (
            vectors.ndim != 2
            or len(vectors) != len(rows)
            or not np.isfinite(vectors).all()
        ):
            raise ValueError("bad local vectors")
        vectors = vectors / np.maximum(
            np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9
        )
    ignored = set(ignored)

    def score(x, y):
        return len(x & y) / math.sqrt(len(x) * len(y)) if x and y else 0.0

    def pairs():
        for first in range(0, len(rows), 32):
            slab = (
                vectors[first : first + 32] @ vectors.T if vectors is not None else None
            )
            for i in range(first, min(first + 32, len(rows))):
                a = rows[i]
                candidates = Counter()
                for word in sorted(labels[i] | combined[i]):
                    if len(index[word]) <= max(150, len(rows) // 4):
                        candidates.update(j for j in index[word] if j > i)
                for word in sorted(definitions[i]):
                    if len(word) >= 2 and len(desc_index[word]) <= max(
                        64, len(rows) // 10
                    ):
                        candidates.update(j for j in desc_index[word] if j > i)
                chosen = {j for j, _ in candidates.most_common(64)}
                chosen.update(j for j in literal[names[i]] if j > i)
                for anchor in a.get("_anchors", ()):
                    chosen.update(j for j in anchors[anchor] if j > i)
                if slab is not None and i + 1 < len(rows):
                    sub = slab[i - first, i + 1 :]
                    chosen.update(
                        i + 1 + int(j)
                        for j in np.argpartition(-sub, min(11, len(sub) - 1))[:12]
                    )
                for j in sorted(chosen):
                    b = rows[j]
                    if tuple(sorted((a["id"], b["id"]))) in ignored:
                        continue
                    same = bool(names[i]) and names[i] == names[j]
                    ng = score(labels[i], labels[j])
                    df = score(definitions[i], definitions[j])
                    vec = float(slab[i - first, j]) if slab is not None else 0
                    shared = len(a.get("_anchors", set()) & b.get("_anchors", set()))
                    common = combined[i] & combined[j]
                    overlap = (
                        math.fsum(weights[ch] for ch in common)
                        / math.sqrt(mass[i] * mass[j])
                        if len(common) >= 3
                        else 0.0
                    )
                    lex = max(ng * 0.78 + df * 0.22, df * 0.68 + ng * 0.32, overlap)
                    semantic = slab is not None and vec >= 0.68
                    if not (
                        same or lex >= 0.36 or overlap >= 0.25 or semantic or shared
                    ):
                        continue
                    reasons = []
                    if same:
                        reasons.append("名称或常用说法相同")
                    elif ng >= 0.34:
                        reasons.append("名称相近")
                    if df >= 0.33:
                        reasons.append("定义相近")
                    if not reasons and overlap >= 0.25:
                        reasons.append("名称与定义用词重合")
                    if semantic:
                        reasons.append("本机语义相近")
                    if shared:
                        reasons.append(f"共用 {shared} 处原句")
                    weight = (
                        1.1
                        if same
                        else lex
                        if slab is None
                        else 0.68 * vec + 0.32 * lex
                    )
                    yield (
                        weight + min(shared, 2) * 0.15,
                        -i,
                        -j,
                        reasons or ["用语有重合"],
                    )

    ranked = heapq.nlargest(limit + 1, pairs())
    # Reorder within the same retrieval window. Keep boundary cases available
    # for separate review instead of silently removing them from the list.
    suggestions = []
    for weight, i, j, reasons in ranked[:limit]:
        a, b = rows[-i], rows[-j]
        warnings = signals(a, b)
        kind = relation(a, b, warnings, weight)
        suggestions.append(
            {
                "left": a["id"],
                "right": b["id"],
                "reasons": reasons,
                "caution": warnings,
                "relation": kind,
            }
        )

    def priority(row):
        if row["relation"] == "可能同义":
            return 0
        if row["relation"] == "可能上下位":
            return 2
        if row["relation"] == "可能相反":
            return 4
        return 3 if row["caution"] else 1

    return sorted(suggestions, key=priority), len(ranked) > limit
