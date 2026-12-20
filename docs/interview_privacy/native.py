"""Research-only local baseline. Read only the two public model directories."""

import json
import re
import sys
import time
from pathlib import Path

from .fixtures import HERE, corpus, sha, write

MODELS = {"p": "model.onnx", "x": "model_quantized.onnx"}
LABELS = {
    "person": "P",
    "phone_number": "I",
    "nric": "I",
    "street_address": "L",
    "date_of_birth": "B",
    "PERSON": "P",
    "GPE": "L",
    "FAC": "L",
    "LOC": "L",
    "ORG": "O",
}
RULES = [
    ("I", r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
    ("I", r"(?<!\d)\d{17}[\dXx](?!\d)|(?<!\d)\d{3}[- ]?\d{4}[- ]?\d{4}(?!\d)"),
    ("I", r"[零〇一二三四五六七八九幺]{3} ?[零〇一二三四五六七八九幺]{4} ?[零〇一二三四五六七八九幺]{4}"),
    ("I", r"(?:微信|QQ号|账号|编号|工号|证件号|联络号)(?:是|为|[：:])?([a-zA-Z0-9_-]{4,})"),
    (
        "B",
        r"(?:生日|出生(?:日期|年月)?)(?:是|为|于|[：:])?([一二三四五六七八九十〇零年月日初腊冬正\d/.-]{5,})",
    ),
    (
        "P",
        r"(?:大家(?:还)?叫[他她我]|都叫[他她我]|喊[他她我]|平时喊|原名|外号|人称|网名是|签字常写)([\u4e00-\u9fff]{2,5})(?=[，。！；、）])",
    ),
    (
        "P",
        r"([大老小阿][赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕张孔曹严华金魏陶姜谢邹喻苏潘葛范彭郎鲁韦马苗方俞任袁柳唐薛雷贺倪罗郝安常齐叶宁时])(?=[，。！；、说在的）])",
    ),
    ("Q", r"[^，。？！：；\s]{0,5}(?:唯一|仅有|第一位|最年轻)[^，。？！：；\s]{2,25}"),
]
# Bounded semantic cues, exchanged as opaque equality classes in the feature-only arm.
CUES = (
    "老师 教师 校医 医生 大夫 村医 水站 仓库 会计 管账 账房 出纳 财务 渡工 摆渡 司机 公交 货车 运输 卖菜 菜摊 修车 护林 邮递 投递 陶工 翻译 学生 编剧 育种 苗圃 统计 工人 书记 主任 村长 校长 经理 护士 教授"
).split()
ROLE = {
    "大夫": "医生",
    "村医": "医生",
    "管账": "会计",
    "卖菜": "菜摊",
    "教师": "老师",
    "摆渡": "渡工",
    "投递": "邮递",
    "苗圃": "育种",
}


def context(text, a, b):
    l = re.split("[。，、：；！？和与]", text[:a])[-1][-9:]
    r = re.split("[。，、：；！？和与]", text[b:])[0][:9]
    options = []
    for word in CUES:
        if word in l:
            options.append((len(l) - l.rindex(word) - len(word), -len(word), word))
        if word in r:
            options.append((r.index(word) + 1, -len(word), word))
    role = min(options)[2] if options else ""
    return ROLE.get(role, role)


def coalesce(spans):
    out = []
    for a, b, t in sorted(set(spans)):
        if a >= b:
            continue
        if out and a < out[-1][1]:
            i, j, k = out.pop()
            a, b, t = i, max(j, b), min((t, k), key="IBQLOP".index)
        out.append((a, b, t))
    return out


def engines(root):
    import numpy as np
    import onnxruntime as rt
    import tokenizers
    from tokenizers import Tokenizer

    versions = dict(onnxruntime=rt.__version__, tokenizers=tokenizers.__version__, numpy=np.__version__)
    funcs = []
    for tag, model in MODELS.items():
        d = root / tag
        files = [model, "tokenizer.json", "config.json"] + (["model.onnx.data"] if tag == "p" else [])
        versions[tag] = {f: sha((d / f).read_bytes()) for f in files}
        conf = json.loads((d / "config.json").read_bytes())["id2label"]
        tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        opt = rt.SessionOptions()
        opt.intra_op_num_threads = 4
        opt.inter_op_num_threads = 1
        session = rt.InferenceSession(str(d / model), sess_options=opt, providers=["CPUExecutionProvider"])

        def run(text, session=session, conf=conf, tok=tok):
            enc = tok.encode(text)
            arrays = dict(input_ids=enc.ids, attention_mask=enc.attention_mask, token_type_ids=enc.type_ids)
            logits = session.run(
                None, {k.name: np.array([arrays[k.name]], dtype=np.int64) for k in session.get_inputs()}
            )[0][0]
            spans = []
            for (a, b), label in zip(enc.offsets, logits.argmax(axis=-1), strict=True):
                code, _, entity = conf[str(label)].partition("-")
                t = LABELS.get(entity)
                if not t or b <= a:
                    continue
                if code in ("I", "E") and spans and spans[-1][1] == a and spans[-1][2] == t:
                    a = spans.pop()[0]
                spans.append((a, b, t))
            return spans

        funcs.append(run)
    return versions, funcs


def features(docs, found):
    keys = {}

    def intern(k):
        return keys.setdefault(k, len(keys) + 1) if k else 0

    result = {}
    for key, text in docs.items():
        for a, b, t in found[key]:
            mark = "〔" + str(len(result) + 1) + "〕"
            result[mark] = [
                key,
                a,
                b,
                t,
                intern(text[a:b]) if t == "P" else 0,
                intern("role:" + r) if t == "P" and (r := context(text, a, b)) else 0,
            ]
    return result


def edges(items, docs):
    persons = [(m, *v[:3]) for m, v in items.items() if v[3] == "P"]
    ties = []
    for (n, k, a, b), (m, j, c, d) in zip(persons, persons[1:]):
        if k != j:
            continue
        between = docs[k][b:c]
        if re.search("同名|不同|两个|现任|前任|另一个|误认|不是|替代|接的|同时", between):
            ties.append([n, m, "separate"])
        elif re.search(
            "人称|都叫|喊我|喊他|喊她|平时喊|外号|原名|常写|还叫|网名是|小名|昵称叫|叫[他她]", between
        ):
            ties.append([n, m, "alias"])
    return ties


def local(found, docs, naive=False):
    items = features(docs, found)
    people = {m: v for m, v in items.items() if v[3] == "P"}
    ids = {m: m for m in people}
    ties = edges(items, docs)

    def join(a, b):
        if not naive and any(
            {ids[x], ids[y]} == {ids[a], ids[b]} for x, y, label in ties if label == "separate"
        ):
            return
        old = ids[b]
        for m in ids:
            if ids[m] == old:
                ids[m] = ids[a]

    if not naive:
        for x, y, label in ties:
            if label == "alias":
                join(x, y)
    for x, (_, _, _, _, i, r) in people.items():
        for y, (_, _, _, _, j, s) in people.items():
            if i == j and (naive or r and r == s):
                join(x, y)
    return [(k, a, b, t + ids.get(m, "")) for m, (k, a, b, t, _, _) in items.items()]


def detect(text, funcs):
    patterns = [
        (m.start(m.lastindex or 0), m.end(m.lastindex or 0), t)
        for t, pattern in RULES
        for m in re.finditer(pattern, text)
    ]
    return coalesce(patterns + [s for f in funcs for s in f(text)])


def main(root):
    t = time.monotonic()
    versions, funcs = engines(root)
    load = time.monotonic() - t
    output = {}
    for project, (docs, _) in corpus().items():
        output[project] = {k: detect(text, funcs) for k, text in docs.items()}
    cache = HERE / "native.json"
    if cache.exists():
        assert json.loads(cache.read_bytes()) == json.loads(json.dumps(output))
        print("Identical detections", json.loads((HERE / "models.json").read_bytes())["versions"] == versions)
        return
    write(cache, output)
    write(
        HERE / "models.json",
        dict(versions=versions, init_s=round(load, 3), detect_s=round(time.monotonic() - t - load, 3)),
    )
    print("local CPU run saved", len(output))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
