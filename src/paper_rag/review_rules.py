"""Local-only glossary, conservative formatting suggestions and import validation."""
from __future__ import annotations

import base64
import csv
import io
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

from paper_rag.feedback import InputProblem
from paper_rag.office_input import validate_package

SPEAKER_KINDS = {"speaker", "说话人", "发言人", "角色"}
# Only mechanical spacing and punctuation differences qualify for grouped approval.
# Protect numbers, questions, corrections, uncertainty, interjections and short answers.
_PROTECTED = re.compile(
    r"[0-9零〇一二三四五六七八九十百千万两亿！？?!…（）()\[\]【】“”《》]|"
    r"不|没|别|并非|无|否|未|可能|好像|大概|应该|也许|或许|似乎|其实|但是|"
    r"肯定|很|太|极其|绝对|确实|最|只|相当|多少|吧|啊|嗯|呃|唉|笑|哭|停顿|沉默|交叠|重叠|听不清"
)
_FORMAT = re.compile(r"[ \t，,。.；;：:、\n]+")
_SOUND_CHECK = re.compile(r"^(?:试音|测试麦克风|调试录音设备|喂[，, ]*喂[，, ]*试音)[，。！、! ]*$")
_DUPLICATE = re.compile(r"(这个|那个|然后|就是|嗯|呃)(?:[，, ]*\1)+")


_CAUTION = re.compile(
    r"\d|[％%‰㎡㎞℃幺两俩廿卅壹贰叁肆伍陆柒捌玖拾佰仟萬億]|"
    r"公斤|千克|公顷|千米|公里|平方|立方|元钱|块钱|万吨|万元|[亩吨]|"
    r"更正|改口|说错|记错|改称|记不清|应该说|或者说|准确[地点]说|好似|差不多|大约|"
    r"几乎|完全|非常|尤其|未必|或许|仅|从来|本来|恐怕|拒绝|否则|方言|口音|听成|音近|同音|"
    r"冇|咱俩|哎|哼|哎哟|嗐|诶|咦|唔|嗯|哩|嘞|[「」『』‘’]|"
    r"\b(?:not|no|never|only|perhaps|maybe)\b", re.I
)
_SENSITIVE_CHANGE = re.compile(
    r"[\d零〇一二三四五六七八九十百千万亿两％%]|金额|单位|数字|数量|日期|时间|时点|编号|角色|发言人|说话人|"
    r"公斤|克重|公顷|千米|公里|平方|立方|人民币|[元亩吨]|否定|改口|程度|不|没|无|非|未|"
    r"只有|仅|极其|似乎|几乎|应该|可能|大概|也许|好像|很|非常|听不清|口音|方言|同音|音近|回听"
)


def needs_individual(original: str, suggestion: str, kind: str = "") -> bool:
    """An exact spelling does not in itself make a material decision safe."""
    return any(_SENSITIVE_CHANGE.search(v) or _CAUTION.search(v)
               for v in (original, suggestion, kind))


_UNCERTAIN = re.compile(
    r"没|不|并非|未曾|无关|否认|别|更正|改口|实际是|说错|记错|口误|也许|似乎|好像|应该|可能|"
    r"大概|非常|尤其|只是|仅|很|听辨|回听|听不清|方言|口音|[嗯呃冇]|沉默|停顿|交叠"
)


def sensitive_context(line: str, start: int, end: int) -> bool:
    """A verified spelling can still sit inside a denial or self-correction."""
    before = re.split(r"[。！？!?\n；;]", line[max(0,start-18):start])[-1]
    after = re.split(r"[。！？!?\n；;]", line[end:end+18], 1)[0]
    return bool(_UNCERTAIN.search(before) or _UNCERTAIN.search(after))


def _format_line(line: str) -> bool:
    # Keep Latin word boundaries, tables, decimals and protected expressions.
    return (len(line.strip()) > 4 and not _PROTECTED.search(line) and not _CAUTION.search(line)
            and "\t" not in line and not re.search(r"[a-zA-Z]", line)
            and not re.search(r"[,.]\s*\d", line))


def simple_format(original: str, suggestion: str, line: str, *, line_checks=None) -> bool:
    """The caller can share a line test only for this read/transaction."""
    if original == suggestion or not original:
        return False
    if line_checks is None:
        allowed = _format_line(line)
    else:
        if line not in line_checks:
            line_checks[line] = _format_line(line)
        allowed = line_checks[line]
    if not allowed:
        return False
    return (_FORMAT.sub("", original) == _FORMAT.sub("", suggestion)
            and original.translate(_WIDTH) == suggestion.translate(_WIDTH))


_WIDTH = str.maketrans({",": "，", ";": "；", ":": "：", " ": "", "\t": "", "\n": ""})


def terms_from_upload(body: dict) -> list[dict]:
    suffix = Path(str(body.get("filename", ""))).suffix.lower()
    raw = body.get("base64", "")
    if not isinstance(raw, str) or len(raw) > 6_000_000 or suffix not in (".csv", ".xlsx"):
        raise InputProblem("请上传不超过 4 MB 的 CSV 或 XLSX 词表。")
    try:
        blob = base64.b64decode(raw, validate=True)
        if len(blob) > 4 * 1024**2:
            raise InputProblem("词表过大，请拆成不超过 4 MB 的文件。")
        if suffix == ".csv":
            try:
                text = blob.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = blob.decode("gb18030")
            return _term_rows(csv.reader(io.StringIO(text)))
        from openpyxl import load_workbook
        stream = io.BytesIO(blob)
        validate_package(stream, spreadsheet=True)
        workbook = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        try:
            sheet = workbook.active
            def cells():
                for row in sheet.iter_rows(max_col=8):
                    if any(cell.data_type == "f" for cell in row):
                        raise InputProblem("词表中含有公式，请将公式粘贴为纯文本再导入。")
                    yield [cell.value for cell in row]
            return _term_rows(cells())
        finally:
            workbook.close()
    except InputProblem:
        raise
    except Exception as exc:
        raise InputProblem("未能读取词表，请检查文件和表头后重新选择。") from exc


def _formula(value):
    # Keep signed values, handles and literal research terms intact.
    text = unicodedata.normalize("NFKC", value).lstrip(" \t\r\n\ufeff\u200b")
    if text.startswith("="):
        return True
    if not text.startswith(("+", "-", "@")):
        return False
    return bool(re.search(r"[()|]|^[-+@]\s*(?:cmd\b|powershell\b|[=+@])|"
                          r"^[-+@]\s*(?:\$?[A-Z]{1,3}\$?\d+|\d+(?:\.\d+)?)\s*[-+*/^&:]", text, re.I))


def _term_rows(rows):
    headings = [str(h or "").strip() for h in next(rows, [])]
    if "标准写法" not in headings:
        raise InputProblem("第一行请填写「标准写法、已知错写、类型、核验依据」四个列名。")
    result = []
    for line, row in enumerate(rows, 2):
        if line > 5001:
            raise InputProblem("词表超过 5000 行，请拆分后再导入。")
        values = {name: str(v if v is not None else "").strip() for name, v in zip(headings, row)}
        if not any(values.values()):
            continue
        aliases = re.split(r"[,，、;；\n]+", values.get("已知错写", ""))
        if not values.get("标准写法") or any(_formula(v) for v in [*values.values(), *aliases]):
            raise InputProblem(f"第 {line} 行缺少标准写法或包含公式，请改成文字。")
        result.append({"canonical": values["标准写法"], "alias": values.get("已知错写", ""),
                       "kind": values.get("类型", "") or "专名", "reason": values.get("核验依据", "")})
    if not result:
        raise InputProblem("表格中没有可导入的词条。")
    return result


_SCOPE_RANK = {"file": 0, "project": 1, "global": 2}


def effective_terms(terms, path):
    """Select one layer for each spelling. Keep independent speaker labels separate."""
    result, seen = [], set()
    for term in sorted(terms, key=lambda t: _SCOPE_RANK[t["scope"]]):
        if term["rel_path"] and term["rel_path"] != path:
            continue
        key = (term["kind"] == "speaker", term["alias"] or term["canonical"])
        if key in seen:
            continue
        result.append(term)
        seen.add(key)
    return result


def local_proposals(segments: list[dict], terms: list[dict], rel_path: str):
    """Match source spans once. Never apply rules recursively to their own output."""
    from pypinyin import lazy_pinyin

    speakers = defaultdict(list)
    known = defaultdict(list)
    phonetic = defaultdict(list)
    keep = {}
    for term in terms:
        if term.get("rel_path") and term["rel_path"] != rel_path:
            continue
        alias, canonical = term["alias"], term["canonical"]
        if term["kind"] == "speaker":
            if term["rel_path"] == rel_path:
                speakers[alias].append(term)
            continue
        rank = _SCOPE_RANK[term["scope"]]
        keep[canonical] = min(rank, keep.get(canonical, len(_SCOPE_RANK)))
        if alias and alias != canonical:
            known[alias].append(term)
        if re.fullmatch(r"[\u3400-\u9fff]{2,16}", canonical):
            phonetic[tuple(lazy_pinyin(canonical))].append(term)

    def suggestions(value, sounds):
        # Compare *eligible* matches for this span. A global spelling cannot
        # reserve a word against a file-specific homophone. Within one layer,
        # keep a standard spelling, then prefer explicit aliases over inference.
        candidates = []
        for term in known.get(value, ()):
            candidates.append((_SCOPE_RANK[term["scope"]], 0, term))
        for term in phonetic.get(sounds, ()):
            if sum(a != b for a, b in zip(value, term["canonical"])) == 1:
                candidates.append((_SCOPE_RANK[term["scope"]], 1, term))
        if not candidates:
            return
        best = min((rank, inferred) for rank, inferred, _ in candidates)
        if keep.get(value, len(_SCOPE_RANK)) <= best[0]:
            return
        seen = set()
        for rank, inferred, term in candidates:
            if (rank, inferred) == best and term["canonical"] not in seen:
                seen.add(term["canonical"])
                yield dict(original=value, suggestion=term["canonical"], evidence=term["reason"],
                           spelling_match="phonetic" if inferred else "exact", rule_id=term.get("id"),
                           reason="与词表中的专名读音相近，请回听核实。" if inferred else
                                  "与词表中记录的错写一致，请核对语境。")

    lengths = sorted({len(k) for k in phonetic}, reverse=True)
    # Prefer the longest occurrence at a position, including already-correct names.
    words = sorted(keep.keys() | known.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, words))) if words else None
    exact_matches = {}
    for seg in segments:
        s = seg["original"]
        base = {"segment_id": seg["id"], "target": "corrected"}
        for term in speakers.get(seg["speaker"], []):
            yield dict(base, original=term["alias"], type="speaker", suggestion=term["canonical"],
                       reason="本次访谈的说话人对照", evidence=term["reason"])
        taken = set()
        if pattern:
            for m in pattern.finditer(s):
                taken.update(range(m.start(), m.end()))
                if m[0] not in exact_matches:
                    sounds = tuple(lazy_pinyin(m[0])) if len(m[0]) in lengths else ()
                    exact_matches[m[0]] = list(suggestions(m[0], sounds))
                for suggestion in exact_matches[m[0]]:
                    yield dict(base, type="entity", start=m.start(), **suggestion)
        if lengths:
            for run in re.finditer(r"[\u3400-\u9fff]+", s):
                sounds = lazy_pinyin(run[0], errors=lambda chars: list(chars))
                if len(sounds) != len(run[0]):
                    continue
                for i in range(len(sounds)):
                    start = run.start() + i
                    if start in taken:
                        continue
                    for n in lengths:
                        if i+n > len(sounds):
                            continue
                        key = tuple(sounds[i:i+n])
                        if key not in phonetic or any(pos in taken for pos in range(start, start+n)):
                            continue
                        for suggestion in suggestions(s[start:start+n], key):
                            yield dict(base, type="entity", start=start, **suggestion)
                        break
        for match in re.finditer(r"(?<=[\u3400-\u9fff])[,;:](?=[\u3400-\u9fff])|[ \t]{2,}", s):
            yield dict(base, type="format", target="readable", start=match.start(), original=match[0],
                       suggestion=match[0].translate(_WIDTH) or " ", reason="整理标点或连续空格")
        if _SOUND_CHECK.fullmatch(s.strip()):
            yield dict(base, type="fold", target="readable", original=s, suggestion="", reason="疑似试音，仅建议折叠")
        for m in _DUPLICATE.finditer(s):
            if len(s.strip()) > len(m[0]):
                yield dict(base, type="format", target="readable", start=m.start(), original=m[0], suggestion=m[1],
                           reason="可能是口语重复，也可能是强调，请逐处核对。")
