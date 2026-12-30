"""Convert selected, in-memory research drafts into unverified candidate rows.

Paths, short keys and old proofs are data only. This module never opens a source,
looks up a project, or accepts an imported verification or approval decision.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import PurePath

from paper_rag.feedback import InputProblem

MAX_FILES = 100
MAX_FILE_BYTES = 16 * 1024**2
MAX_TOTAL_BYTES = 32 * 1024**2
MAX_ROWS = 10_000
MAX_REFERENCES = 20_000
KINDS = {
    "claim": ("论点", "候选论点", "论证", "判断"),
    "counter": ("反例", "反证", "限定条件"),
    "checkpoint": ("研究问题", "问题", "分歧", "争议", "待听", "回听", "待核", "待办"),
    "paraphrase": ("匿名转述", "转述", "脚注", "引注"),
    "fact": ("复算", "事实", "数值"),
    "mapping": ("映射", "对照"),
}
LABELS = {label: kind for kind, labels in KINDS.items() for label in labels}
LABEL = re.compile("|".join(LABELS))
BRACKETS = re.compile(r"[\[［【]([^\[\]［］【】\n]{1,500})[\]］】](?!\()")
KEY = r"[\w.-]{1,80}"
# Explicit identity crosswalks stay in the original private file. A bibliography
# author, or an unlabelled name in ordinary prose, is not an identity crosswalk.
IDENTITY = re.compile(
    r"(?:身份|姓名|实名|真名|化名|匿名代号)(?:与(?:化名|实名|代号))?(?:映射|对照|对应|关联表)|"
    r"(?:真实姓名|受访者姓名|原始姓名|真实身份|受访人姓名|身份证号|real[_ -]?name)\s*(?:[：:=]|$)|"
    r"(?:^|[\s，。、；【|])(?:姓名|实名|真名|本名|原名|身份证号码)\s*[：:=]",
    re.I,
)
PRIVATE = "已跳过身份对照内容。请另选只含匿名编号的材料。"
LOCATOR_FIELDS = {
    "source_key": ("来源编号", "来源代码", "材料编号", "文献编号", "编号", "source_id"),
    "kb": ("资料库", "知识库", "库别", "库"),
    "project": ("项目", "项目名"),
    "relative_path": ("相对路径", "库内相对路径", "库内路径", "来源路径", "文件路径", "来源相对路径"),
    "edition": ("稿本", "稿次", "版本"),
    "revision": ("版本校验值", "版本校验前缀", "版本前缀", "revision_prefix"),
    "basis": ("编号口径", "定位口径"),
    "range": ("定位值", "定位范围", "片段范围"),
    "start_marker": ("起点标记", "首标记"),
    "end_marker": ("终点标记", "尾标记"),
    "quote": ("原句", "原话", "逐字引文"),
    "proof": ("原句校验值",),
    "page": ("文件页", "物理页", "PDF页", "文件页码"),
    "printed_page": ("印刷页", "印刷页码", "书页"),
    "segment_id": ("发言ID", "片段ID"),
    "location": ("位置标签", "location_label"),
    "time": ("时间码", "发言时间"),
    "line_range": ("行号", "来源行号"),
    "role": ("用途", "证据用途"),
    "source_version": (), "review_version": (), "speaker_hint": (), "version_label": (),
}
FIELDS = {
    "kind": ("类型", "类别"), "title": ("标题",), "topic": ("主题", "研究问题"),
    "work": ("文件", "稿件", "稿件名", "稿件文件"),
    "note_id": ("当前稿脚注", "脚注编号", "脚注号", "注号", "脚注"),
    "chapter": ("章节",), "paragraph": ("段落", "段落号"),
    "excerpt": ("段落开头", "段落摘录", "稿件片段"),
    "statement": ("表述", "陈述", "内容", "正文", "候选论点", "匿名转述", "转述", "论点", "反例", "分歧", "待听", "复算"),
    "note_text": ("脚注正文", "脚注内容"), "note_kind": (), "word_paragraph": (),
}
KB = {"一手资料": "primary", "一手资料库": "primary", "一手库": "primary", "理论库": "theory", "理论文献": "theory"}
EDITION = {
    "原稿": "original", "原件": "original", "原始稿": "original", "原文": "original",
    "确认稿": "confirmed", "已确认稿": "confirmed", "已发布确认稿": "confirmed",
}


def _value(item, key, *aliases):
    for name in (key, *aliases):
        v = item.get(name)
        if v is None or v == "":
            continue
        if type(v) not in (str, int, float) or re.search(r"[\0\ud800-\udfff]", str(v)):
            raise InputProblem("字段格式无效，请用文本或数字填写。")
        return str(v).strip()
    return ""


def _basename(name):
    return unicodedata.normalize("NFC", name.replace("\\", "/").rsplit("/", 1)[-1])


def _origin(item, file, line):
    n = item.get("line")
    name = _basename(_value(item, "file")) or file
    if len(name) > 255 or re.search(r"[\x00-\x1f]", name):
        raise InputProblem("原文件名称无效，请核对。")
    return dict(file=name, line=n if type(n) is int and n > 0 else line)


def _warn(warnings, origin, reason):
    if len(warnings) >= MAX_ROWS:
        raise InputProblem("异常记录过多，请先检查表头和文件格式，后续内容未读取。")
    warnings.append(f"{origin['file']} 第 {origin['line']} 行 · {reason}")


def _private_columns(headers):
    keys = {key.strip().lower() for key in headers}
    return (bool(keys & {"姓名", "实名", "真名", "本名", "原名", "身份证号码"})
            or {"name", "pseudonym"} <= keys or any(IDENTITY.search(k) for k in keys))


def _locator(item, origin, warnings):
    if _private_columns(item):
        raise InputProblem(PRIVATE)
    loc = {k: v for k, aliases in LOCATOR_FIELDS.items() if (v := _value(item, k, *aliases))}
    if any(IDENTITY.search(v) for v in loc.values()):
        raise InputProblem(PRIVATE)
    if not loc.keys() - {"project", "role", "kb", "edition"} and item.get("external") is not True:
        return None
    loc.update(origin)
    if "kb" in loc:
        loc["kb"] = KB.get(loc["kb"], loc["kb"])
    if "edition" in loc:
        value = loc["edition"]
        if re.fullmatch("[a-fA-F0-9]{8,64}", value) and "revision" not in loc:
            loc["revision"] = loc.pop("edition")
        elif value in EDITION:
            loc["edition"] = EDITION[value]
        elif value not in ("confirmed", "original"):
            loc["version_label"] = loc.pop("edition")
            _warn(warnings, origin, "稿本名称未识别，保留版本标记待核。")
    if "relative_path" in loc:
        path = unicodedata.normalize("NFC", loc["relative_path"].replace("\\", "/"))
        if ":" in path or path.startswith("~") or any(not p or p.startswith(".") for p in path.split("/")):
            loc.pop("relative_path")
            loc["external"] = True
            _warn(warnings, origin, "库外路径或链接未读取，请在项目中另行关联。")
        else:
            loc["relative_path"] = path
    if item.get("external") is True:
        loc.pop("relative_path", None)
        loc["external"] = True
    if loc.get("basis") in ("文件页", "物理页", "PDF页") and loc.get("range"):
        loc.setdefault("page", loc["range"])
    if "page" in loc:
        if re.fullmatch("[1-9][0-9]{0,7}", loc["page"]):
            loc["page"] = int(loc["page"])
        else:
            loc.setdefault("range", loc.pop("page"))
            _warn(warnings, origin, "文件页不是单个页码，保留范围待核。")
    return loc


def _inline(text, origin, warnings):
    result = []
    for match in BRACKETS.finditer(text):
        body = match[1].replace("＠", "@")
        if "@" not in body:
            continue
        for part in re.split(rf"[;；,，、]\s*(?={KEY}\s*@)", body):
            key, _, span = part.partition("@")
            if not re.fullmatch(KEY, key.strip()) or not span.strip() or "@" in span:
                _warn(warnings, origin, "引注格式不清，请核对来源编号和定位值。")
                continue
            loc = dict(origin, source_key=key.strip(), range=span.strip())
            # An unlabelled number may be a printed page, a line or a segment.
            if m := re.fullmatch(r"(?:文件页|物理页|PDF第?)\s*([1-9][0-9]{0,7})页?", span.strip()):
                loc["page"] = int(m[1])
            result.append(loc)
    return result


def _row(item, origin, warnings, project=""):
    if not isinstance(item, dict):
        raise InputProblem("条目应为一行表格或 JSON 对象。")
    origin = _origin(item, **origin)
    data = {k: _value(item, k, *aliases) for k, aliases in FIELDS.items()}
    if _private_columns(item) or any(IDENTITY.search(v) for v in data.values()):
        raise InputProblem(PRIVATE)
    row_project = _value(item, "project", *LOCATOR_FIELDS["project"])
    if row_project and project and row_project != project:
        raise InputProblem("条目和清单的项目不同，已跳过。")
    if project or row_project:
        data["project"] = row_project or project
    if item.get("table") is True:
        data["table"] = True
    if data["work"]:
        data["work"] = _basename(data["work"])
    values = item.get("locators", item.get("references"))
    if values is None:
        loc = _locator(item, origin, warnings)
        locs = [loc] if loc else []
    else:
        if not isinstance(values, list) or not all(isinstance(v, dict) for v in values):
            raise InputProblem("请将多个来源放在 locators 数组中。")
        locs = []
        for v in values:
            if loc := _locator(v, _origin(v, **origin), warnings):
                locs.append(loc)
    if not locs:
        locs = _inline(data["statement"] + "\n" + data["note_text"], origin, warnings)
    if "project" in data:
        for loc in locs:
            if loc.get("kb") != "theory" and loc.setdefault("project", data["project"]) != data["project"]:
                raise InputProblem("来源与条目所属项目不同，已跳过。")
    kind = data["kind"]
    if not kind:
        kind = next((LABELS[k] for k in LABELS if item.get(k)), "")
    if not kind and locs and not (data["note_id"] or data["statement"] or data["excerpt"]):
        kind = "source"
    if not kind:
        kind = "paraphrase" if data["note_id"] else "checkpoint"
    data["kind"] = LABELS.get(kind, kind)
    if data["kind"] not in KINDS and data["kind"] != "source":
        raise InputProblem("无法识别研究条目类型，未导入。")
    if data["kind"] == "source":
        if len(locs) != 1 or not locs[0].get("source_key"):
            raise InputProblem("来源映射缺少唯一编号。")
        return dict(origin, **data, locators=locs)
    data["statement"] = data["statement"] or data["excerpt"] or data["note_text"] or data["topic"] or data["title"]
    if not data["statement"] and data["note_id"]:
        data["statement"] = f"脚注 {data['note_id']}，待核对稿件段落"
    if not data["statement"]:
        raise InputProblem("未找到正文、脚注或研究问题。")
    data["title"] = data["title"] or data["chapter"] or data["topic"] or data["statement"][:80]
    return dict(origin, **data, locators=locs)


def _table(text, sep, file, warnings):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    headers = [s.strip() for s in next(reader, [])]
    if _private_columns(headers):
        raise InputProblem(PRIVATE)
    if not headers or not all(headers) or len(headers) != len(set(headers)):
        raise InputProblem("表头缺失或重复，请补充唯一列名。")
    while True:
        origin = dict(file=file, line=reader.line_num + 1)
        values = next(reader, None)
        if values is None:
            break
        if not any(values):
            continue
        if len(headers) != len(values):
            _warn(warnings, origin, "列数与表头不一致，已跳过。")
            continue
        item = dict(zip(headers, values))
        try:
            yield _row(item, origin, warnings)
        except InputProblem as exc:
            _warn(warnings, origin, str(exc))


def _json(text, file, warnings):
    # The hook visits objects on their closing brace. Track the actual opening
    # line for each object even in multi-line arrays with escaped braces.
    def object_lines():
        stack, pos, line = [], 0, 1
        while m := token.search(text, pos):
            pos = m.end()
            if m[0] == '"':
                _, pos = json.decoder.scanstring(text, pos)
            elif m[0] == "\n":
                line += 1
            elif m[0] == "{":
                stack.append(line)
            else:
                yield stack.pop()

    def object_hook(pairs):
        if len(numbers) > MAX_ROWS + MAX_REFERENCES + 2:
            raise OverflowError
        obj = dict(pairs)
        if len(pairs) != len(obj):
            raise InputProblem("JSON 字段重名，请为每个字段保留一个值。")
        numbers[id(obj)] = next(lines)
        return obj

    token = re.compile(r'["{}\n]')
    numbers, lines = {}, object_lines()
    doc = json.loads(text, object_pairs_hook=object_hook)
    project = ""
    if isinstance(doc, dict) and ("rows" in doc or "sources" in doc):
        rows, sources = doc.get("rows", []), doc.get("sources", [])
        project = _value(doc, "project", *LOCATOR_FIELDS["project"])
    else:
        rows, sources = doc if isinstance(doc, list) else [doc], []
    if not isinstance(rows, list) or not isinstance(sources, list):
        raise InputProblem("JSON 清单的 rows 和 sources 需要使用数组。")
    if len(rows) + len(sources) > MAX_ROWS:
        raise OverflowError
    for entries, source in ((sources, True), (rows, False)):
        for item in entries:
            origin = dict(file=file, line=numbers.get(id(item), 1))
            if source and isinstance(item, dict):
                item = dict(item, kind="source")
            try:
                yield _row(item, origin, warnings, project)
            except InputProblem as exc:
                _warn(warnings, origin, str(exc))


def _markdown(text, file, warnings):
    title = section = topic = fence = ""
    unclassified = 0
    headers = []
    private_depth = 0
    private_table = False
    lines = text.splitlines()
    for line, raw in enumerate(lines, 1):
        s = raw.strip()
        if s.startswith(("```", "~~~")):
            if not fence or fence == s[:3]:
                fence = "" if fence else s[:3]
            continue
        if not s:
            headers = []
            private_table = False
        if not s or fence or re.fullmatch(r"[|: -]+", s):
            continue
        origin = dict(file=file, line=line)
        heading = re.match(r"#{1,6}\s+", s)
        body = re.sub(r"^(?:#{1,6}\s+|[-+*>]\s+)?(?:[一二三四五六七八九十\d]+(?:[、．]\s*|\.\s+))?", "", s)
        body = body.strip("* ")
        depth = len(heading[0].strip()) if heading else 0
        if private_depth:
            if not depth or depth > private_depth:
                continue
            private_depth = 0
        table = body.count("|") >= 2
        if not table:
            headers = []
            private_table = False
        elif _private_columns(body.strip("|").split("|")) or (
            line < len(lines) and "|" in lines[line] and re.fullmatch(r"[|:\s-]+", lines[line])
        ):
            headers = [cell.strip() for cell in body.strip("|").split("|")]
            private_table = _private_columns(headers)
            if private_table:
                _warn(warnings, origin, PRIVATE)
            continue
        if private_table:
            continue
        if IDENTITY.search(body):
            private_depth = depth
            _warn(warnings, origin, PRIVATE)
            continue
        label = LABEL.match(body.lstrip("【["))
        if heading:
            title = body[:180]
            section = LABELS[label[0]] if label else ""
            if body.startswith("研究问题"):
                topic = (body.partition("：")[2] or body.partition(":")[2])[:180]
            if not re.search("[：:@＠]", body):
                continue
        kind = LABELS[label[0]] if label else section
        if headers:
            cells = [cell.strip() for cell in body.strip("|").split("|")]
            structured = set(headers).intersection(
                LOCATOR_FIELDS["relative_path"] + LOCATOR_FIELDS["page"] + FIELDS["note_id"]
            )
            if structured and "来源编号" in headers and len(headers) == len(cells) == len(set(headers)):
                try:
                    yield _row(dict(zip(headers, cells), table=True), origin, warnings)
                except InputProblem as exc:
                    _warn(warnings, origin, str(exc))
                continue
            kind = kind or next((LABELS[h] for h in headers if h in LABELS), "")
        locs = _inline(body, origin, warnings)
        note = re.match(r"\[\^([^\]]+)\][:：]", body)
        if not kind and not locs and not note:
            unclassified += 1
            continue
        if headers:
            body = "| " + " | ".join(headers) + " |\n" + body
        yield _row(dict(kind=kind or "paraphrase", title=title, topic=topic, statement=body,
                        table=table, work=file, paragraph=str(line),
                        note_id=note[1] if note else "", locators=locs), origin, warnings)
    if unclassified:
        warnings.append(f"{file} 有 {unclassified} 行未标明研究类型或引注，未转为候选。")


def _word(raw, file, warnings):
    from .manuscript import parse

    doc = parse(raw, ".docx")
    if doc["orphan_notes"]:
        warnings.append(f"{file} 有未关联到正文的注释，请核对 Word 原稿。")
    private_table = False
    for p in doc["paragraphs"]:
        if p.get("toc") or p["bibliography"]:
            continue
        origin = dict(file=file, line=p["paragraph"])
        if not p["table"]:
            private_table = False
        if (IDENTITY.search(p["text"]) or (p["table"] and _private_columns([p["text"]]))
                or any(IDENTITY.search(n["content"]) for n in p["notes"])):
            private_table = p["table"]
            _warn(warnings, origin, PRIVATE)
            continue
        if private_table:
            continue
        if p["manual"]:
            _warn(warnings, origin, "存在修订、域或注释疑点，请核对 Word 原稿。")
        refs = _inline(p["text"], origin, warnings)
        if refs:
            yield _row(dict(work=file, paragraph=p["paragraph"], excerpt=p["text"], table=p["table"],
                            kind="paraphrase", locators=refs), origin, warnings)
        for note in p["notes"]:
            yield _row(dict(work=file, paragraph=p["paragraph"], excerpt=p["text"], table=p["table"],
                            note_text=note["content"], note_kind=note["kind"], note_id=note["id"],
                            kind="paraphrase"), origin, warnings)


def _join_notes(entries, warnings):
    """Group rows for one exact manuscript anchor, never on note number alone."""
    grouped, word = {}, defaultdict(list)
    for r in entries:
        if not r["note_id"] or not r["work"]:
            continue
        if r["file"].lower().endswith(".docx"):
            word[r["work"], r["note_id"]].append(r)
        elif r["kind"] == "paraphrase":
            key = tuple(r.get(k) for k in ("file", "project", "work", "note_id", "note_kind", "chapter", "paragraph",
                                           "excerpt", "statement", "topic", "title", "note_text"))
            if key in grouped:
                grouped[key]["locators"].extend(r["locators"])
                r["_skip"] = True
            else:
                grouped[key] = r
    works = {key[0] for key in word}
    for r in grouped.values():
        if r["work"] not in works:
            continue
        candidates = word.get((r["work"], r["note_id"]), [])
        if not r["excerpt"] or len(candidates) != 1 or not candidates[0]["excerpt"].startswith(r["excerpt"]):
            _warn(warnings, r, "脚注号和段落开头未能唯一对应 Word 原稿，保留原定位。")
            continue
        p = candidates[0]
        if (r["note_text"] and r["note_text"] != p["note_text"]) or (
            r["note_kind"] and r["note_kind"] != p["note_kind"]
        ):
            _warn(warnings, r, "脚注正文与 Word 原稿不同，保留原定位。")
            continue
        r.update(word_paragraph=p["paragraph"], note_text=p["note_text"], note_kind=p["note_kind"])
        if p.get("table"):
            r["table"] = True
        if not p["locators"]:
            p["_skip"] = True
    return [r for r in entries if not r.get("_skip")]


def _map_sources(rows, mappings, warnings):
    # Match a printed page only if explicitly paired in the chosen mapping
    # table. Never apply an inferred offset or copy a proof to another range.
    index = defaultdict(list)
    for loc in mappings:
        span = loc.get("printed_page", loc.get("range", ""))
        index[loc["source_key"], span].append(loc)
    for r in rows:
        for loc in r["locators"]:
            key = loc.get("source_key")
            if not key or loc.get("external"):
                continue
            span = loc.get("printed_page", loc.get("range", ""))
            source = index.get((key, ""), [])
            exact = index.get((key, span), []) if span else []
            if len(source) > 1 or len(exact) > 1 or any(m.get("external") for m in source + exact):
                _warn(warnings, loc, "来源映射不唯一或位于库外，未自动关联。")
                continue
            merged = loc.copy()
            for candidate in source + exact:
                fields = ["project", "kb", "relative_path", "edition", "revision"]
                if exact and candidate is exact[0]:
                    # A numeric line, segment or time is never a page.
                    basis = loc.get("basis")
                    if basis and basis != candidate.get("basis") and not (
                        "printed_page" in candidate and basis in ("印刷页", "印刷页码", "书页")
                    ):
                        continue
                    fields.extend(["page", "printed_page"])
                additions = {k: candidate[k] for k in fields if k in candidate}
                if any(merged[k] != v for k, v in additions.items() if k in merged):
                    _warn(warnings, loc, "来源映射与项目、稿本或版本记录冲突，保留原定位。")
                    break
                merged.update(additions)
            else:
                loc.update(merged)


def _parse(name, raw, warnings):
    suffix = PurePath(name).suffix.lower()
    if suffix == ".docx":
        yield from _word(raw, name, warnings)
        return
    text = raw.decode("utf-8-sig")
    if "\0" in text:
        raise InputProblem("请另存为 UTF-8 文本再试。")
    if suffix in (".md", ".markdown"):
        yield from _markdown(text, name, warnings)
    elif suffix in (".tsv", ".csv"):
        yield from _table(text, "\t" if suffix == ".tsv" else ",", name, warnings)
    elif suffix == ".json":
        yield from _json(text, name, warnings)
    else:
        raise InputProblem("请选择 Markdown、TSV、CSV、JSON 或 DOCX。")


def parse_files(files: list[dict]) -> dict:
    """Preflight local bytes. Counts refer to draft mentions, never verified sources."""
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise InputProblem("请一次选择 1 至 100 份研究底稿。")
    warnings, entries, mappings = [], [], []
    seen = set()
    size = mentions = 0
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("data"), bytes):
            raise InputProblem("请提供所选文件的内容。")
        raw, name = item["data"], _basename(_value(item, "name"))
        if not name or len(name) > 255 or re.search(r"[\x00-\x1f]", name) or name.casefold() in seen:
            raise InputProblem("请检查底稿名称，避免选择同名文件。")
        seen.add(name.casefold())
        size += len(raw)
        if len(raw) > MAX_FILE_BYTES or size > MAX_TOTAL_BYTES:
            raise InputProblem("单份底稿最多 16 MB，合计最多 32 MB，请分批预检。")
        try:
            before = len(entries) + len(mappings) + len(warnings)
            for row in _parse(name, raw, warnings):
                if row["kind"] == "source":
                    mappings.extend(row["locators"])
                else:
                    entries.append(row)
                    mentions += len(row["locators"])
                if len(entries) + len(mappings) > MAX_ROWS or mentions > MAX_REFERENCES:
                    raise OverflowError
            if before == len(entries) + len(mappings) + len(warnings):
                warnings.append(f"{name} 未找到可转换条目，请检查引注、表头或研究类型。")
        except OverflowError:
            raise InputProblem("条目超过一万条或引注超过两万处，请拆分底稿。") from None
        except InputProblem as exc:
            warnings.append(f"{name} · {exc}")
        except UnicodeError:
            warnings.append(f"{name} 无法解码，请将文本另存为 UTF-8。")
        except json.JSONDecodeError as exc:
            warnings.append(f"{name} 第 {exc.lineno} 行 JSON 格式错误，未读取。")
        except csv.Error:
            warnings.append(f"{name} 表格字段过长或引号不匹配，此后内容未读取。")
        except (ValueError, RecursionError):
            warnings.append(f"{name} 数据格式或嵌套层数异常，未能完整读取。")
        except Exception:
            if not name.lower().endswith(".docx"):
                raise
            warnings.append(f"{name} 无法读取，请另存为普通 DOCX 后重试。")
    rows = _join_notes(entries, warnings)
    _map_sources(rows, mappings, warnings)
    refs = [loc for r in rows for loc in r["locators"]]
    mapped = {(loc["kb"], loc.get("project"), loc["relative_path"]) for loc in refs
              if loc.get("relative_path") and loc.get("kb") in ("primary", "theory")}
    fields = ("project", "kb", "relative_path", "source_key", "edition", "revision", "basis", "range",
              "start_marker", "end_marker", "page", "printed_page", "line_range", "time", "location",
              "segment_id", "quote", "proof")
    ranges = {tuple(loc.get(k) for k in fields) for loc in refs}
    unresolved = sum(not loc.get("relative_path") or loc.get("kb") not in ("primary", "theory") for loc in refs)
    counts = dict(files=len(files), rows=len(rows), citations=len(refs), unique_ranges=len(ranges),
                  mapped_sources=len(mapped), unresolved=unresolved, without_citations=sum(not r["locators"] for r in rows),
                  warnings=len(warnings))
    return dict(rows=rows, warnings=warnings, counts=counts)
