"""Bounded local inference, anchored review candidates and same-string search. Never downloads a model."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict

from paper_rag.evidence_store import check
from paper_rag.indexer import compute_file_sha256
from paper_rag.platform_utils import check_unlinked

from .identity import mark

HASHES = {
    "p": {
        "model.onnx": "b9fd1677ec0d908fdcd439341304cf324129dcb9bbe98b271d8e9e3e3b185d61",
        "tokenizer.json": "436a31d5834272f60ece0cac944abdda1e990a0ac07bea15520235b4f515a382",
        "config.json": "318ba5f2842e39e3be6158a8d6c9562122627dee1f13edf8ed28a1ca060f04c1",
        "model.onnx.data": "adab9ef31cbe23558871c9467ccb40e36ed5f5f54eb20fb620532c3de24c06fd",
    },
    "x": {
        "model_quantized.onnx": "7f8e1a4dac9c65d880b41c8ebedda02f074536f5ab249bdae66cfe41ae709dee",
        "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
        "config.json": "fbcd62e5b97cf06ce28fb6eaf8f39d6e1e6c82ea9519e3df9c5adfb8571bff32",
    },
}
LABELS = {
    "person": "person",
    "phone_number": "contact",
    "nric": "id",
    "street_address": "place",
    "date_of_birth": "birth",
    "PERSON": "person",
    "GPE": "place",
    "LOC": "place",
    "FAC": "place",
    "ORG": "org",
}
RULES = [
    ("contact", r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"),
    ("id", r"(?<!\d)\d{6}[- ]?\d{8}[- ]?\d{3}[\dXx](?!\d)"),
    ("contact", r"(?<!\d)(?:\+?86[- ]?)?(?:1[3-9]\d|000)[- ]?\d{4}[- ]?\d{4}(?!\d)"),
    ("contact", r"(?<!\d)0\d{2,3}[- ]\d{7,8}(?!\d)"),
    (
        "contact",
        r"[零〇一二三四五六七八九幺]{3}[- ]?[零〇一二三四五六七八九幺]{4}[- ]?[零〇一二三四五六七八九幺]{4}",
    ),
    (
        "contact",
        r"(?:手机|电话|手机号|联络号|QQ号|微信号?|邮箱|联系方式)(?:是|为|[：:])?\s*([a-zA-Z0-9_+.-]{4,})",
    ),
    (
        "id",
        r"(?:证件号|身份证号?码?|银行卡号?|社保号|车队编号|账号|工号)(?:是|为|[：:])?\s*([\da-zA-Z_-]{4,})",
    ),
    ("id", r"(?:车牌号?(?:是|为|[：:])?|挂)([\u4e00-\u9fff][A-Z][·•-]?[A-Z0-9\u4e00-\u9fff]{5,6})"),
    (
        "birth",
        r"(?:生日|出生(?:日期|年月)?)(?:是|为|于|[：:])?([一二三四五六七八九十〇零年月日初腊冬正\d/.-]{5,})",
    ),
    (
        "person",
        r"(?:我叫|姓名[:：]|名字叫|名叫|大家(?:还)?叫[他她我]|都叫[他她我]|喊[他她我]|平时喊|原名|外号|人称|昵称|网名|签字常写)(?:是|叫|为)?\s*([\u4e00-\u9fff]{2,5})(?=[，,。！；、）\s]|$)",
    ),
    (
        "person",
        r"([老小阿大][赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕张孔曹严华金魏陶姜谢邹喻苏潘葛范彭郎鲁韦马苗方俞任袁柳唐薛雷贺倪罗郝安常齐叶宁时江徐林刘黄程])(?=[，,。！；、说在的）\s]|$)",
    ),
    (
        "place",
        r"(?:家在|现住|住址|住在|地址|住)(?:是|为|在|[:：])?([\u4e00-\u9fffA-Za-z0-9-]{2,24}(?:村|巷|里|弄|街|路|镇|苑|号|栋|室|单元)[甲乙丙]?)",
    ),
    (
        "rare",
        r"(?:全[村镇县市乡省区校院]|[岛湾]上|[镇县村湾]里|当地|本[县村镇]|[\u4e00-\u9fff]{2}市)?(?:首批里)?(?:唯一|仅有|第一位|最年轻)[^，,。？！：；\s]{2,28}",
    ),
]
RULES = [(ty, re.compile(pattern)) for ty, pattern in RULES]
DIGITS = str.maketrans("０１２３４５６７８９－＠．：", "0123456789-@.:")


def _load(root, tag):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    d = root / tag
    for name, digest in HASHES[tag].items():
        p = check_unlinked(d / name, root.parent)
        if not p.is_file() or compute_file_sha256(p) != digest:
            raise ValueError("model")
    labels = json.loads((d / "config.json").read_bytes())["id2label"]
    tokenizer = Tokenizer.from_file(str(d / "tokenizer.json"))
    opt = ort.SessionOptions()
    opt.intra_op_num_threads = 3
    opt.inter_op_num_threads = 1
    opt.log_severity_level = 3
    name = "model.onnx" if tag == "p" else "model_quantized.onnx"
    session = ort.InferenceSession(str(d / name), sess_options=opt, providers=["CPUExecutionProvider"])

    def infer(text):
        for offset in range(0, len(text), 320):
            part = text[offset : offset + 368]
            encoding = tokenizer.encode(part)
            arrays = {
                "input_ids": encoding.ids,
                "attention_mask": encoding.attention_mask,
                "token_type_ids": encoding.type_ids,
            }
            result = session.run(
                None, {k.name: np.array([arrays[k.name]], dtype=np.int64) for k in session.get_inputs()}
            )[0][0]
            entities = []
            for (i, j), label in zip(encoding.offsets, result.argmax(axis=-1), strict=True):
                prefix, _, name = labels[str(label)].partition("-")
                kind = LABELS.get(name)
                if not kind or j <= i:
                    continue
                if prefix in ("I", "E") and entities and entities[-1][1] == i and entities[-1][2] == kind:
                    i = entities.pop()[0]
                entities.append((i, j, kind))
            for a, b, t in entities:
                yield a + offset, b + offset, t
            if offset + len(part) == len(text):
                break

    return infer


def models(cfg):
    root = cfg.model_cache_dir / "privacy-v1"
    found = {}
    for tag, label in [("p", "个人信息"), ("x", "通用实体")]:
        try:
            found[label] = _load(root, tag)
        except Exception:  # noqa: BLE001, S112 - optional providers raise different errors, including paths.
            continue
    return found


def candidates(text, engines):
    hits = []
    for kind, rule in RULES:
        for m in rule.finditer(text.translate(DIGITS)):
            a, b = m.span(m.lastindex or 0)
            hits.append((a, b, kind, "规则"))
    for label, run in engines.items():
        for a, b, kind in run(text):
            if kind == "place":
                tail = re.match(r"(?:[东西南北]门|[东西南北]坡|巷口|口|[0-9０-９]+[栋室号])", text[b:])
                if tail:
                    b += len(tail[0])
            hits.append((a, b, kind, label))
    priority = ("id", "contact", "birth", "rare", "place", "org", "person")
    combined = []
    for a, b, kind, reason in sorted(set(hits)):
        if not 0 <= a < b <= len(text) or not text[a:b].strip():
            continue
        evidence = [{"start": a, "stop": b, "kind": kind, "reason": reason}]
        if combined and combined[-1][1] > a:
            i, j, old, prior = combined.pop()
            a, b = i, max(j, b)
            kind = min((old, kind), key=priority.index)
            evidence = prior + evidence
        combined.append((a, b, kind, evidence))
    return combined


def scan(cfg, state, did, body, engines):
    doc = state["docs"][did]
    check(not doc["scan_done"] and doc["progress"] == body.get("offset"), "扫描进度已变化，请刷新。")
    offset = doc["progress"]
    names = list(engines)
    if offset:
        check(doc["engines"] == names, "本机检测模型发生变化，请恢复原模型或选择仅用规则继续。")
    doc["engines"] = names
    doc["profile"] = "规则" + ("、" + "、".join(names) if names else "（未使用模型）")
    if doc.get("partial_models"):
        doc["profile"] = "部分使用模型，后续仅规则"
    # During a supplemental scan preserve explicit local decisions and queue only uncovered pieces.
    marked = defaultdict(list)
    for m in doc["marks"]:
        if m["field"] == "text":
            marked[m["unit"]].append((m["start"], m["stop"]))
    for i in range(offset, min(len(doc["units"]), offset + 16)):
        text = doc["units"][i]["text"]
        for a, b, kind, evidence in candidates(text, engines):
            why = "、".join(dict.fromkeys(e["reason"] for e in evidence))
            overlap = len({(e["start"], e["stop"], e["kind"]) for e in evidence}) > 1
            remaining = [(a, b)]
            for l, r in marked[i]:
                pieces = []
                for x, y in remaining:
                    if r <= x or l >= y:
                        pieces.append((x, y))
                    else:
                        if x < l:
                            pieces.append((x, l))
                        if y > r:
                            pieces.append((r, y))
                remaining = pieces
            for x, y in remaining:
                if not text[x:y].strip():
                    continue
                clue = why + (" · 范围有交叠" if overlap or (x, y) != (a, b) else "")
                pos = {"unit": i, "field": "text", "start": x, "stop": y, "exact": text[x:y]}
                doc["marks"].append(dict(mark(state, pos, kind, why=clue), evidence=evidence))
        doc["progress"] = i + 1
    doc["scan_done"] = doc["progress"] == len(doc["units"])


def normalized(s):
    values = []
    offsets = []
    for i, char in enumerate(s):
        for c in unicodedata.normalize("NFKC", char).casefold():
            if c not in " \t　·-":
                values.append(c)
                offsets.append(i)
    return "".join(values), offsets


def repeat(state, did, body):
    target = next((x for x in state["docs"][did]["marks"] if x["id"] == body.get("id")), None)
    check(target and target["kind"] == "person", "请选择一处人物称呼。")
    query = normalized(target["exact"])[0]
    check(2 <= len(query) <= 64, "请使用至少两个字的称呼查找。")
    for doc in state["docs"].values():
        if doc["stale"] or not doc["scan_done"]:
            continue
        intervals = defaultdict(list)
        for m in doc["marks"]:
            if m["field"] == "text":
                intervals[m["unit"]].append((m["start"], m["stop"]))
        for i, u in enumerate(doc["units"]):
            text = u["text"]
            value, index = normalized(text)
            for m in re.finditer(re.escape(query), value):
                a, b = index[m.start()], index[m.end() - 1] + 1
                if any(l < b and r > a for l, r in intervals[i]):
                    continue
                pos = {"unit": i, "field": "text", "start": a, "stop": b, "exact": text[a:b]}
                doc["marks"].append(mark(state, pos, "person", why="同字回查，待核对"))
                intervals[i].append((a, b))


def install(cfg, chosen):
    """Accept only the two verified offline models. Never execute input code or overwrite an old pack."""
    import shutil
    import tempfile
    from pathlib import Path

    source = check_unlinked(Path(chosen)).resolve()
    root = check_unlinked(cfg.model_cache_dir).resolve()
    target = check_unlinked(root / "privacy-v1", root)
    check(not target.exists(), "当前已有模型目录，为保护现有文件未覆盖。请先检查原目录。")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prv-", dir=root) as workspace:
        folder = Path(workspace) / "models"
        for key, expected in HASHES.items():
            d = folder / key
            d.mkdir(parents=True)
            for filename, digest in expected.items():
                item = check_unlinked(source / key / filename, source)
                check(
                    item.is_file() and item.stat().st_size <= 520 * 1024**2,
                    "模型包不完整，请选择包含 p 和 x 两个子目录的文件夹。",
                )
                dest = d / filename
                shutil.copyfile(item, dest)
                check(compute_file_sha256(dest) == digest, "模型版本或内容不符，未启用。请核对文件来源。")
        folder.rename(target)
    return {"installed": True}


def sweep(state, *, include_checked):
    """Discover unmarked repetitions without copying a label or a decision to the second mention."""
    terms = defaultdict(set)
    docs = [d for d in state["docs"].values() if not d["stale"] and d["scan_done"]]
    for doc in docs:
        for m in doc["marks"]:
            if m["kind"] != "person" or m["choice"] == "keep":
                continue
            value = normalized(m["exact"])[0]
            # A token from a clock or amount may be classified as a person. Never spread
            # a bare number or punctuation across a project. Keep the initial hit and
            # allow the researcher to request an explicit search for numeric aliases.
            if not any(c.isalpha() for c in value):
                continue
            if not 2 <= len(value) <= 24 or re.fullmatch(
                r"(?:说话人|受访者|发言人|访谈者|提问者|采访者|speaker)\d*", value
            ):
                continue
            terms[value[0]].add(value)
    ordered = {c: sorted(v, key=lambda t: (-len(t), t)) for c, v in terms.items()}
    for doc in docs:
        if not include_checked and (doc.get("searched") or doc.get("profile") == "手动检查"):
            continue
        doc["searched"] = True
        covered = defaultdict(set)
        for m in doc["marks"]:
            if m["field"] == "text":
                covered[m["unit"]].update(range(m["start"], m["stop"]))
        for i, u in enumerate(doc["units"]):
            s = u["text"]
            value, index = normalized(s)
            for j, c in enumerate(value):
                if index[j] in covered[i]:
                    continue
                for query in ordered.get(c, ()):
                    if not value.startswith(query, j):
                        continue
                    a, b = index[j], index[j + len(query) - 1] + 1
                    if covered[i].isdisjoint(range(a, b)):
                        hit = {"unit": i, "field": "text", "start": a, "stop": b, "exact": s[a:b]}
                        doc["marks"].append(mark(state, hit, "person", why="项目内重现，可能是普通词"))
                        covered[i].update(range(a, b))
                        break
