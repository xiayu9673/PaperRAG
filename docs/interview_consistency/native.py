"""Local-only, no reference import. PaperRAG Qwen3 ONNX + character overlap, sound and rules."""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter
from functools import lru_cache
from pathlib import Path

import numpy as np
from pypinyin import lazy_pinyin

from paper_rag.embedder import LocalEmbedder

from .dataset import ROOT, universe, write


def clean(s):
    return re.sub(r"[^\u3400-\u9fff0-9]", "", s)


def grams(s, k=2):
    s = clean(s)
    return {s[i : i + k] for i in range(len(s) - k + 1)}


@lru_cache(maxsize=1024)
def phonetics(s):
    words = lazy_pinyin(clean(s))
    return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def alias(a, b, terms):
    return any((x in a and y in b) or (x in b and y in a) for x, y in terms)


def rank(units, terms, vectors):
    features = {}
    tokens = {i: grams(x["text"]) for i, x in units.items()}
    freq = Counter(w for grams0 in tokens.values() for w in grams0)
    weights = {w: 1 + math.log((len(units) + 1) / (count + 1)) for w, count in freq.items()}

    def total(keys):
        return math.fsum(weights[k] for k in sorted(keys))

    for link in universe(units):
        x, y = link.split("~")
        a, b = units[x]["text"], units[y]["text"]
        common = tokens[x] & tokens[y]
        lexical = total(common) / max(1, min(total(tokens[x]), total(tokens[y])))
        vec = float(np.dot(vectors[x], vectors[y]))
        sound = bool(phonetics(a) & phonetics(b))
        glossary = alias(a, b, terms)
        value = round(0.53 * vec + 0.40 * lexical + 0.07 * sound + 0.30 * glossary, 6)
        features[link] = {"score": value, "lex": round(lexical, 6), "vec": round(vec, 6), "alias": glossary}
    return features


def shortlist(features, k=1, channel="score"):
    rows = {}
    for link in features:
        for i in link.split("~"):
            rows.setdefault(i, []).append(link)
    top = set()
    for links in rows.values():
        ordered = sorted(links, key=lambda x: (-features[x][channel], x))
        top.update(ordered[:k])
    if channel == "score":
        top.update(x for x in features if features[x]["alias"])
    return sorted(top)


DIGITS = str.maketrans("〇零一二两三四五六七八九", "001223456789")


def number(s):
    s = s.translate(DIGITS)
    if s.isdigit():
        return int(s)
    if s.count("十") == 1:
        left, right = s.split("十")
        if (not left or left.isdigit()) and (not right or right.isdigit()):
            return int(left or 1) * 10 + int(right or 0)
    return None


def date(s):
    year = re.search(r"([12]\d{3}|[一二][〇零一二三四五六七八九]{3})年", s)
    month = re.search(r"([0-9一二三四五六七八九十]{1,3})月", s)
    day = re.search(r"([0-9一二三四五六七八九十]{1,3})[日号]", s)
    y = number(year[1]) if year else None
    if y and ("回忆" in s or "访谈" in s):
        y -= 2 if "前年" in s else int("去年" in s)
    return y, number(month[1]) if month else None, number(day[1]) if day else None


def nearname(a, b):
    for i in range(len(a) - 2):
        x = a[i : i + 3]
        if not re.fullmatch(r"[\u4e00-\u9fff]{3}", x):
            continue
        for j in range(len(b) - 2):
            y = b[j : j + 3]
            if sum(m != n for m, n in zip(x, y)) == 1 and lazy_pinyin(x) == lazy_pinyin(y):
                return True
    return False


def label(a, b, policy, feat):
    s = a + " " + b

    def either(pattern):
        return bool(re.search(pattern, s))

    def opposite(p, q):
        return bool((re.search(p, a) and re.search(q, b)) or (re.search(p, b) and re.search(q, a)))

    if either("重名|两个村|两个人|无关|县外|不同地方|不是同一|和.{0,6}分开"):
        return "N", "存在明确排除线索"
    if feat["alias"]:
        return "V", "项目词表中有相应异写"
    if feat["lex"] < 0.046 and feat["vec"] < 0.76:
        return "N", "缺少共享主题"
    if policy:
        if either("旧规定|更新前|不得少于|至少.{1,6}次") or not either("应|必|严禁|禁止|不得|须|规定"):
            return "N", "未找到适用的规范差别"
        if either("实际上|实际|另收|还是|上锁|直到|还在|才|一结|跑了|只做"):
            return "R", "同题材料出现要求与执行线索"
        return "N", "无明确执行落差"
    if either("分不清|不知道.{0,8}谁|年份没|只知道姓|念起来都|两个姓|说不清|搞不清") or (
        ("听说" in a or "传" in a) and ("听说" in b or "传" in b)
    ):
        return "U", "身份或时间未能确定"
    if (
        either("公历|农历|最后没有|可能|不记得|没听说|不同的人")
        or opposite("申请|招标|预算|试运行|批复", "获批|运营|实付|正式|挂牌")
        or opposite("开闸", "关闸")
    ):
        return "N", "阶段、模态或口径可能不同"
    if any(x != y for x, y in zip(date(a), date(b)) if x is not None and y is not None):
        return "T", "同题的日期表达不符"
    if either("办公室|委员会|中心|管理局|政府|服务站|办事处") and either(
        "[\\u4e00-\\u9fff]{1,4}(办|中心|站|委|局)"
    ):
        return "A", "机构名或简称线索"
    if nearname(clean(a), clean(b)):
        return "V", "近形同音专名候选"
    if either("我觉得|我当时想|只想|我不觉得|不对，是|并非没有|没参加|从没说不"):
        return "N", "个人态度或自我修正"
    neg = r"不|没有|没人|没|未|从未|根本|仅|只|无一"
    if (
        bool(re.search(neg, a)) != bool(re.search(neg, b))
        or opposite("全|都", "没|不|留了")
        or opposite("一顿", "两顿")
    ):
        return "C", "极性、全称或数量线索不同"
    if (feat["lex"] >= 0.18 or feat["vec"] >= 0.81) and opposite(
        "垫|签|代|分|批准|同意|集合|放水", "借|垫|代|签|分|批准|反对|到齐|送水"
    ):
        return "C", "相同动作的主体或说法有差别"
    return "N", "本机规则未识别差异"


def solve(data, cache):
    start = time.monotonic()
    model = LocalEmbedder(cache_dir=Path(cache), idle_unload_seconds=0)
    texts = list(dict.fromkeys(row["text"] for d in data.values() for row in d["units"].values()))
    mat = model.embed_documents(texts)
    assert mat.shape == (len(texts), 1024)
    mat = mat / np.linalg.norm(mat, axis=1, keepdims=True)
    vecs = dict(zip(texts, mat, strict=True))
    prep = time.monotonic() - start
    result = {}
    for k, d in data.items():
        t = time.monotonic()
        units = d["units"]
        f = rank(units, d["terms"], {i: vecs[v["text"]] for i, v in units.items()})
        menu = shortlist(f)
        verdicts = {}
        for link in menu:
            x, y = link.split("~")
            a, b = units[x], units[y]
            decision, why = label(a["text"], b["text"], bool({a["doc"], b["doc"]} & set("PQ")), f[link])
            verdicts[link] = [decision, a["text"], b["text"], why]
        result[k] = dict(features=f, menu=menu, verdicts=verdicts, seconds=round(time.monotonic() - t, 5))
    return dict(name=model.model_name, embed_s=round(prep, 4), projects=result)


if __name__ == "__main__":
    import sys

    data = json.loads((ROOT / "inputs.json").read_text("utf8"))
    r = solve(data, Path(sys.argv[1]).resolve())
    print(r["name"], r["embed_s"], sum(len(d["menu"]) for d in r["projects"].values()))
    write("native.json", r)
